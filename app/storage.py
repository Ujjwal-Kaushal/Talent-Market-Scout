"""Checkpoint and preference stores share the lifetime of the application."""

from contextlib import ExitStack
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.memory import InMemoryStore

from .history import setup_history
from .models import Settings


def open_storage(stack: ExitStack, settings: Settings, directory: Path):
    """Register resources as they open so a failed setup still releases connections."""
    if settings.database_url:
        from langgraph.checkpoint.postgres import PostgresSaver
        from langgraph.store.postgres import PostgresStore
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        pool = stack.enter_context(
            ConnectionPool(
                settings.database_url,
                min_size=1,
                max_size=5,
                # An idle database connection may have closed since its last use.
                check=ConnectionPool.check_connection,
                kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            )
        )
        saver, store = PostgresSaver(pool), PostgresStore(pool)
        saver.setup()
        store.setup()
    else:
        pool = None
        saver = stack.enter_context(SqliteSaver.from_conn_string(str(directory / "runs.sqlite")))
        saver.setup()
        store = InMemoryStore()
        # Local fallback mirrors opt-in currency to disk across restarts.
        for file in directory.glob("*.currency"):
            store.put(("preferences", file.stem), "currency", {"currency": file.read_text()})
    setup_history(pool, directory)
    return saver, store, pool
