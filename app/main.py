"""Single-process web service. Checkpoints survive process restarts."""
import json
import secrets
from collections import deque
from time import monotonic
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from threading import Lock
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from pydantic import Field
from psycopg.errors import UndefinedTable
from psycopg import OperationalError
from starlette.middleware.sessions import SessionMiddleware

from .graph import build_graph, retry_payload
from .metrics import build_brief, display_name, markdown, report_identity
from .models import MAX_SEARCH_RETRIES, Contract, Money, Plan, Settings, Text
from .providers import ModelFailure, Provider
from .trace import open_trace, trace, tracing


class ScoutSessions:
    """Allow plain HTTP sessions only when both ends are loopback."""

    def __init__(self, app, secret_key):
        self.secure = SessionMiddleware(app, secret_key=secret_key, same_site="strict", https_only=True)
        self.local = SessionMiddleware(app, secret_key=secret_key, same_site="strict", https_only=False)

    async def __call__(self, scope, receive, send):
        loopback = {"127.0.0.1", "::1"}
        local = scope.get("scheme") == "http" and all(
            scope.get(key) and scope[key][0] in loopback for key in ("server", "client")
        )
        await (self.local if local else self.secure)(scope, receive, send)


class Start(Contract):
    text: str = Field(min_length=2, max_length=600)
    review: bool = False


class Rerun(Contract):
    days: int = Field(ge=1, le=90, strict=True)


class Reply(Contract):
    id: str
    action: str
    answers: list[Text] = Field(default_factory=list, max_length=3)
    plan: Plan | None = None


class Preference(Contract):
    currency: Money | None = None


def create_app(settings, directory=Path(".local")):
    if settings.render and not settings.demo_mode and not settings.database_url:
        raise RuntimeError("Live Render deployments require DATABASE_URL.")
    if not settings.demo_mode and not all((settings.google_api_key, settings.adzuna_app_id,
                                           settings.adzuna_app_key, settings.session_secret)):
        raise RuntimeError("Set live credentials and SESSION_SECRET before disabling demo mode.")
    directory.mkdir(exist_ok=True)
    keyfile = directory / "session.key"
    if not settings.session_secret and not keyfile.exists():
        keyfile.write_text(secrets.token_hex(32))
    active, errors = set(), {}
    submissions = deque()
    lock = Lock()

    @asynccontextmanager
    async def lifespan(app):
        with ExitStack() as stack:
            if settings.database_url:
                from langgraph.checkpoint.postgres import PostgresSaver
                from langgraph.store.postgres import PostgresStore
                from psycopg.rows import dict_row
                from psycopg_pool import ConnectionPool
                pool = stack.enter_context(ConnectionPool(settings.database_url, min_size=1, max_size=5,
                    kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}))
                saver, store = PostgresSaver(pool), PostgresStore(pool)
                app.state.pool = pool
                saver.setup()
                store.setup()
            else:
                saver = stack.enter_context(SqliteSaver.from_conn_string(str(directory / "runs.sqlite")))
                store = InMemoryStore()
                # Local fallback mirrors opt-in currency to disk across restarts.
                for file in directory.glob("*.currency"):
                    store.put(("preferences", file.stem), "currency", {"currency": file.read_text()})
            app.state.graph = build_graph(Provider(settings), saver, store)
            app.state.trace = open_trace(directory / "scout.log")
            for handler in app.state.trace.handlers:
                stack.callback(handler.close)
            app.state.store = store
            app.state.executor = stack.enter_context(ThreadPoolExecutor(max_workers=2))
            yield

    app = FastAPI(lifespan=lifespan)

    @app.exception_handler(UndefinedTable)
    async def missing_table(request, exc):
        return JSONResponse(status_code=503, content={
            "detail": "A required database table is missing. Restore the LangGraph tables before retrying."
        })

    @app.exception_handler(OperationalError)
    async def database_unavailable(request, exc):
        return JSONResponse(status_code=503, content={
            "detail": "Database unavailable. Check the database connection and retry."
        })
    app.add_middleware(ScoutSessions, secret_key=settings.session_secret or keyfile.read_text())

    def owner(request):
        if "uid" not in request.session:
            raise HTTPException(401, "Open the home page first.")
        return request.session["uid"]

    def config(request, run):
        return {"configurable": {"thread_id": owner(request) + ":" + run}, "max_concurrency": 3}

    def retry_id(cfg):
        return uuid5(NAMESPACE_URL, "scout-retry:" + cfg["configurable"]["thread_id"]).hex

    def submit(cfg, payload):
        key = cfg["configurable"]["thread_id"]
        if len(active) >= 6:
            raise HTTPException(429, "Busy. Please try again shortly.")
        if settings.render and not settings.demo_mode:
            now = monotonic()
            while submissions and submissions[0] <= now - 3600:
                submissions.popleft()
            if len(submissions) >= settings.hourly_actions:
                raise HTTPException(429, "Hourly research limit reached. Please try again later.")
            submissions.append(now)
        active.add(key)

        def work():
            try:
                with tracing(app.state.trace, key.split(":")[-1], settings):
                    trace("resume" if isinstance(payload, Command) else "start",
                          mode="demo" if settings.demo_mode else settings.model_name)
                    try:
                        result = app.state.graph.invoke(payload, cfg)
                    except Exception as exc:
                        trace("failed", error=type(exc).__name__)
                        raise
                    trace("paused" if result.get("__interrupt__") else "finished",
                          status=result.get("status"), matches=len(result.get("jobs", {})))
            except ModelFailure as exc:
                errors[key] = str(exc)
            except Exception:
                errors[key] = "Run failed. Check provider settings and try again."
            finally:
                with lock:
                    active.discard(key)
        app.state.executor.submit(work)

    def snapshot(cfg):
        key = cfg["configurable"]["thread_id"]
        if key in active:
            return {"status": "running"}
        if key in errors:
            return {"status": "failed", "message": errors[key]}
        snap = app.state.graph.get_state(cfg)
        if not snap.values:
            raise HTTPException(404, "Unknown run")
        for task in snap.tasks:
            for pause in task.interrupts:
                return {"status": "awaiting_input", "id": pause.id, **pause.value}
        values = snap.values
        if "result" in values:
            result = values["result"]
            # Present older checkpoints using their saved evidence, without a new search.
            if "insights" in result and "compensation" not in result and values.get("batches"):
                notes = result["run_notes"]
                result = build_brief(values, notes["source"] == "Synthetic demo").model_dump(mode="json")
                result["run_notes"]["retrieved"] = notes["retrieved"]
            return {"status": values["status"], "result": result}
        if snap.next:
            return {"status": "failed", "message": "Execution interrupted. Start a new search."}
        return {k: values[k] for k in ("status", "message") if k in values}

    @app.get("/")
    def home(request: Request):
        request.session.setdefault("uid", uuid4().hex)
        return FileResponse(Path(__file__).with_name("index.html"))

    @app.get("/healthz")
    def health():
        if settings.database_url:
            with app.state.pool.connection(timeout=3) as conn:
                conn.execute("SELECT 1 FROM checkpoints, store LIMIT 0")
        return {"ok": True, "demo": settings.demo_mode}

    @app.get("/preferences")
    def preferences(request: Request):
        item = app.state.store.get(("preferences", owner(request)), "currency")
        return {"currency": item.value["currency"] if item else None}

    @app.put("/preferences")
    def save(request: Request, data: Preference):
        ns = ("preferences", owner(request))
        if data.currency:
            app.state.store.put(ns, "currency", data.model_dump())
        else:
            app.state.store.delete(ns, "currency")
        if not settings.database_url:
            path = directory / (owner(request) + ".currency")
            if data.currency:
                path.write_text(data.currency)
            else:
                path.unlink(missing_ok=True)
        return data

    @app.post("/runs", status_code=202)
    def start(request: Request, data: Start):
        run = uuid4().hex
        pref = preferences(request)["currency"]
        with lock:
            submit(config(request, run), dict(**data.model_dump(), preference=pref or ""))
        return {"run_id": run}

    @app.get("/runs/{run}")
    def status(request: Request, run: str):
        cfg = config(request, run)
        with lock:
            response = snapshot(cfg)
        notes = response.get("result", {}).get("run_notes")
        if notes:
            # Keep both exports available after the host goes idle.
            identity = report_identity(notes, run)
            response["identity"] = identity
            plan = notes["plans"][-1]
            result = response["result"].copy()
            original = f"{plan['variants'][0]} in {plan.get('location', '')}"
            result["summary"] = result["summary"].replace(
                original, f"{identity['role']} in {identity['location']}", 1)
            if rec := result.get("recommendations"):
                result["recommendations"] = dict(rec, title=display_name(rec["title"]))
            response["result"] = result
            response["markdown"] = markdown(result)
        if notes and notes["relevant"] < notes["plans"][-1]["target"] and notes["retries"] < MAX_SEARCH_RETRIES:
            child = retry_id(cfg)
            if app.state.graph.get_state(config(request, child)).values.get("result"):
                response["retry_run_id"] = child
        return response

    @app.post("/runs/{run}/rerun", status_code=202)
    def rerun(request: Request, run: str, data: Rerun):
        # Read only this session's checkpoint. Never carry old ads or batches forward.
        source = app.state.graph.get_state(config(request, run)).values
        if not source:
            raise HTTPException(404, "Unknown run")
        if not source.get("result"):
            raise HTTPException(409, "Wait for a completed report before changing the range.")
        plan = Plan(**{**source["plan"], "days": data.days, "expand_dates": False})
        new_run = uuid4().hex
        payload = dict(text=source["text"], request=source["request"], review=False,
                       exchanges=source.get("exchanges", []), preference=source.get("preference", ""),
                       plan=plan.model_dump())
        with lock:
            submit(config(request, new_run), payload)
        return {"run_id": new_run}

    @app.post("/runs/{run}/retry", status_code=202)
    def retry(request: Request, run: str):
        cfg = config(request, run)
        # Reopening a previous report or double-clicking must not fork its budget.
        child = retry_id(cfg)
        dest = config(request, child)
        with lock:
            source = app.state.graph.get_state(cfg).values
            if not source:
                raise HTTPException(404, "Unknown run")
            try:
                payload = retry_payload(source)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            key = dest["configurable"]["thread_id"]
            if key not in active and not app.state.graph.get_state(dest).values:
                errors.pop(key, None)
                submit(dest, payload)
        return {"run_id": child}

    @app.post("/runs/{run}/resume", status_code=202)
    def resume(request: Request, run: str, data: Reply):
        cfg = config(request, run)
        with lock:
            pending = snapshot(cfg)
            if pending.get("id") != data.id:
                raise HTTPException(409, "This question is no longer pending.")
            if pending["kind"] == "clarify":
                if data.action != "answer" or len(data.answers) != len(pending["questions"]):
                    raise HTTPException(422, "Answer each question.")
                value = data.answers
            elif data.action == "cancel":
                value = {"action": "cancel"}
            elif data.action == "approve" and data.plan and data.plan.country == pending["plan"]["country"]:
                value = {"action": "approve", "plan": data.plan.model_dump()}
            else:
                raise HTTPException(422, "Check the edited plan.")
            submit(cfg, Command(resume=value))
        return {"run_id": run}

    @app.get("/runs/{run}/brief")
    def download(request: Request, run: str, format: str = "json"):
        response = status(request, run)
        result = response.get("result")
        if not result or format not in {"json", "md"}:
            raise HTTPException(409, "Brief unavailable")
        name = response["identity"]["filename"]
        headers = {"Content-Disposition": f'attachment; filename="{name}.{format}"'}
        if format == "md":
            return Response(response["markdown"], media_type="text/markdown", headers=headers)
        return Response(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                        media_type="application/json", headers=headers)

    return app


app = create_app(Settings())
