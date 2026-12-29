"""Optional Celery worker for distributed research execution.

The web process remains the default execution path. When CELERY_BROKER_URL is
set, this module serializes only the graph thread ID and JSON payload; the
worker opens its own application lifespan and uses the same checkpoint store.
"""

import asyncio
from pathlib import Path

from celery import Celery
from langgraph.types import Command

from .models import Settings

settings = Settings()
celery_app = Celery(
    "talent_market_scout",
    broker=settings.celery_broker_url or None,
    backend=(settings.celery_result_backend or "rpc://")
    if settings.celery_broker_url
    else None,
)


def encode_payload(payload):
    if isinstance(payload, Command):
        return {"__command_resume__": payload.resume}
    return payload


def decode_payload(payload):
    if isinstance(payload, dict) and "__command_resume__" in payload:
        return Command(resume=payload["__command_resume__"])
    return payload


@celery_app.task(name="scout.execute_run", ignore_result=True)
def execute_run(thread_id: str, payload: dict, invocation: str):
    """Run one checkpointed graph invocation in a Celery worker process."""

    async def run():
        from .main import create_app

        app = create_app(settings, Path(".local"))
        async with app.router.lifespan_context(app):
            cfg = {"configurable": {"thread_id": thread_id}, "max_concurrency": 3}
            status = app.state.task_status
            if not status.move(thread_id, invocation, "queued", "running"):
                return {}
            try:
                result = app.state.graph.invoke(decode_payload(payload), cfg)
            except Exception:
                status.move(thread_id, invocation, "running", "failed")
                raise RuntimeError("Research invocation failed") from None
            status.move(thread_id, invocation, "running", "done")
            return result

    result = asyncio.run(run())
    return {"status": result.get("status"), "paused": bool(result.get("__interrupt__"))}


def enqueue(thread_id: str, payload, invocation: str):
    execute_run.apply_async(args=(thread_id, encode_payload(payload), invocation),
                            queue="scout.research", retry=False)
