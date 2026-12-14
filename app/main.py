"""Application factory and lifecycle. Start with uvicorn app.main:app."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from psycopg.errors import UndefinedTable

from .api import ScoutSessions, register_routes
from .graph import build_graph
from .models import Settings
from .providers import Provider
from .runs import RunManager
from .storage import open_storage
from .trace import open_trace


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

    app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")), name="static")
    register_routes(app, settings, directory, RunManager(app, settings))
    return app


app = create_app(Settings())
