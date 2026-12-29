"""Application factory and lifecycle. Start with uvicorn app.main:app."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from psycopg.errors import UndefinedTable

from .accounts import Accounts
from .api import ScoutSessions, register_routes
from .auth import AuthLimit, router
from .graph import build_graph
from .models import Settings
from .monitoring import install_monitoring
from .providers import Provider
from .runs import RunManager
from .storage import open_storage
from .trace import open_trace


class WorkspaceAssets(StaticFiles):
    """Revalidate unversioned assets so browsers pick up new releases."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(settings: Settings, directory: Path = Path(".local")) -> FastAPI:
    """Validate deployment settings before allocating storage or workers."""
    if settings.render and not settings.demo_mode and not settings.database_url:
        raise RuntimeError("Live Render deployments require DATABASE_URL.")
    if not settings.demo_mode and not all(
        (
            settings.google_api_key,
            settings.adzuna_app_id,
            settings.adzuna_app_key,
            settings.session_secret,
        )
    ):
        raise RuntimeError("Set live credentials and SESSION_SECRET before disabling demo mode.")
    directory.mkdir(exist_ok=True)
    keyfile = directory / "session.key"
    if not settings.session_secret and not keyfile.exists():
        keyfile.write_text(secrets.token_hex(32))

    @asynccontextmanager
    async def lifespan(app):
        with ExitStack() as stack:
            saver, store, app.state.pool = open_storage(stack, settings, directory)
            app.state.accounts = Accounts(app.state.pool, directory)
            if settings.celery_broker_url:
                from .task_status import TaskStatus

                app.state.task_status = TaskStatus(app.state.pool, directory)
            app.state.auth_limit = AuthLimit()
            app.state.graph = build_graph(
                Provider(settings, app.state.telemetry), saver, store, app.state.telemetry
            )
            app.state.trace = open_trace(directory / "scout.log")
            for handler in app.state.trace.handlers:
                stack.callback(handler.close)
            app.state.store = store
            app.state.executor = stack.enter_context(ThreadPoolExecutor(max_workers=2))
            yield

    app = FastAPI(lifespan=lifespan)
    app.state.telemetry = install_monitoring(app, settings.metrics_token.strip())
    app.include_router(router)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # Never echo rejected credentials or malformed auth payloads.
        if request.url.path.startswith("/auth/"):
            return JSONResponse(
                {"detail": "Enter a valid email and complete all fields."}, status_code=422
            )
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(UndefinedTable)
    async def missing_table(request, exc):
        return JSONResponse(
            status_code=503,
            content={
                "detail": "A required database table is missing. Restore the LangGraph tables before retrying."
            },
        )

    @app.exception_handler(OperationalError)
    async def database_unavailable(request, exc):
        return JSONResponse(
            status_code=503,
            content={"detail": "Database unavailable. Check the database connection and retry."},
        )

    app.add_middleware(ScoutSessions, secret_key=settings.session_secret or keyfile.read_text())

    app.mount("/static", WorkspaceAssets(directory=Path(__file__).with_name("static")), name="static")
    register_routes(app, settings, directory, RunManager(app, settings))
    return app


app = create_app(Settings())
