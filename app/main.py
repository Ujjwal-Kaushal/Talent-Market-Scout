"""Single-process web service. Checkpoints survive process restarts."""
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from pydantic import Field
from starlette.middleware.sessions import SessionMiddleware

from .graph import build_graph
from .metrics import markdown
from .models import Contract, Money, Plan, Settings, Text
from .providers import Provider


class Start(Contract):
    text: str = Field(min_length=2, max_length=600)
    review: bool = False


class Reply(Contract):
    id: str
    action: str
    answers: list[Text] = Field(default_factory=list, max_length=3)
    plan: Plan | None = None


class Preference(Contract):
    currency: Money | None = None


def create_app(settings, directory=Path(".local")):
    if not settings.demo_mode and not all((settings.google_api_key, settings.adzuna_app_id,
                                           settings.adzuna_app_key, settings.session_secret)):
        raise RuntimeError("Set live credentials and SESSION_SECRET before disabling demo mode.")
    directory.mkdir(exist_ok=True)
    keyfile = directory / "session.key"
    if not settings.session_secret and not keyfile.exists():
        keyfile.write_text(secrets.token_hex(32))
    active, errors = set(), {}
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
                saver.setup()
                store.setup()
            else:
                saver = stack.enter_context(SqliteSaver.from_conn_string(str(directory / "runs.sqlite")))
                store = InMemoryStore()
                # Local fallback mirrors opt-in currency to disk across restarts.
                for file in directory.glob("*.currency"):
                    store.put(("preferences", file.stem), "currency", {"currency": file.read_text()})
            app.state.graph = build_graph(Provider(settings), saver, store)
            app.state.store = store
            app.state.executor = stack.enter_context(ThreadPoolExecutor(max_workers=2))
            yield

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret or keyfile.read_text(),
                       same_site="strict", https_only=bool(settings.database_url))

    def owner(request):
        if "uid" not in request.session:
            raise HTTPException(401, "Open the home page first.")
        return request.session["uid"]

    def config(request, run):
        return {"configurable": {"thread_id": owner(request) + ":" + run}, "max_concurrency": 3}

    def submit(cfg, payload):
        key = cfg["configurable"]["thread_id"]
        if len(active) >= 6:
            raise HTTPException(429, "Busy. Please try again shortly.")
        active.add(key)

        def work():
            try:
                app.state.graph.invoke(payload, cfg)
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
            return {"status": "completed", "result": values["result"]}
        if snap.next:
            return {"status": "failed", "message": "Execution interrupted. Start a new search."}
        return {k: values[k] for k in ("status", "message") if k in values}

    @app.get("/")
    def home(request: Request):
        request.session.setdefault("uid", uuid4().hex)
        return FileResponse(Path(__file__).with_name("index.html"))

    @app.get("/healthz")
    def health():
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
        with lock:
            return snapshot(config(request, run))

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
        result = status(request, run).get("result")
        if not result or format not in {"json", "md"}:
            raise HTTPException(409, "Brief unavailable")
        headers = {"Content-Disposition": f'attachment; filename="brief.{format}"'}
        if format == "md":
            return Response(markdown(result), media_type="text/markdown", headers=headers)
        return JSONResponse(result, headers=headers)

    return app


app = create_app(Settings())
