"""Session-scoped endpoints for research, preferences and exports."""

import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from langgraph.types import Command
from pydantic import Field
from starlette.middleware.sessions import SessionMiddleware

from .auth import owner
from .history import list_reports
from .markets import MARKETS
from .models import MAX_SEARCH_RETRIES, Contract, Money, Plan, Settings, Text
from .presentation import prepare_report
from .runs import RunManager
from .workflow.search import retry_payload


class ScoutSessions:
    """Allow plain HTTP sessions only when both ends are loopback."""

    def __init__(self, app, secret_key):
        self.secure = SessionMiddleware(
            app,
            secret_key=secret_key,
            same_site="strict",
            https_only=True,
            session_cookie="scout_session",
        )
        self.local = SessionMiddleware(
            app,
            secret_key=secret_key,
            same_site="strict",
            https_only=False,
            session_cookie="scout_session",
        )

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


def config(request: Request, run: str) -> dict:
    """Scope every checkpoint lookup to the signed session, including retries."""
    return {"configurable": {"thread_id": owner(request) + ":" + run}, "max_concurrency": 3}


def retry_id(cfg: dict) -> str:
    return uuid5(NAMESPACE_URL, "scout-retry:" + cfg["configurable"]["thread_id"]).hex


def register_routes(app: FastAPI, settings: Settings, directory: Path, runs: RunManager):
    @app.get("/healthz")
    def health():
        if settings.database_url:
            with app.state.pool.connection(timeout=3) as conn:
                conn.execute("SELECT 1 FROM checkpoints, store LIMIT 0")
        return {"ok": True, "demo": settings.demo_mode}

    @app.get("/markets")
    def markets():
        return sorted(MARKETS.values())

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
        with runs.lock:
            runs.submit(config(request, run), dict(**data.model_dump(), preference=pref or ""))
        return {"run_id": run}

    @app.get("/api/history")
    def history(request: Request):
        return JSONResponse(
            list_reports(app.state, directory, owner(request)),
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/runs/{run}")
    def status(request: Request, run: str):
        cfg = config(request, run)
        with runs.lock:
            response = runs.snapshot(cfg)
        notes = response.get("result", {}).get("run_notes")
        if notes:
            prepare_report(response, notes, run)
        if (
            notes
            and notes["relevant"] < notes["plans"][-1]["target"]
            and notes["retries"] < MAX_SEARCH_RETRIES
        ):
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
        payload = dict(
            text=source["text"],
            request=source["request"],
            review=False,
            exchanges=source.get("exchanges", []),
            preference=source.get("preference", ""),
            plan=plan.model_dump(),
        )
        with runs.lock:
            runs.submit(config(request, new_run), payload)
        return {"run_id": new_run}

    @app.post("/runs/{run}/retry", status_code=202)
    def retry(request: Request, run: str):
        cfg = config(request, run)
        # Reopening a previous report or double-clicking must not fork its budget.
        child = retry_id(cfg)
        dest = config(request, child)
        with runs.lock:
            source = app.state.graph.get_state(cfg).values
            if not source:
                raise HTTPException(404, "Unknown run")
            try:
                payload = retry_payload(source)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            key = dest["configurable"]["thread_id"]
            if key not in runs.active and not app.state.graph.get_state(dest).values:
                runs.errors.pop(key, None)
                runs.submit(dest, payload)
        return {"run_id": child}

    @app.post("/runs/{run}/resume", status_code=202)
    def resume(request: Request, run: str, data: Reply):
        cfg = config(request, run)
        with runs.lock:
            pending = runs.snapshot(cfg)
            if pending.get("id") != data.id:
                raise HTTPException(409, "This question is no longer pending.")
            if pending["kind"] == "clarify":
                if data.action != "answer" or len(data.answers) != len(pending["questions"]):
                    raise HTTPException(422, "Answer each question.")
                value = data.answers
            elif data.action == "cancel":
                value = {"action": "cancel"}
            elif (
                data.action == "approve"
                and data.plan
                and data.plan.country == pending["plan"]["country"]
            ):
                value = {"action": "approve", "plan": data.plan.model_dump()}
            else:
                raise HTTPException(422, "Check the edited plan.")
            runs.submit(cfg, Command(resume=value))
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
        return Response(
            json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            media_type="application/json",
            headers=headers,
        )
