"""Process-local scheduling and status for checkpointed graph runs."""

from collections import deque
from threading import Lock
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from langgraph.types import Command

from .metrics import build_brief
from .models import Settings
from .providers import ModelFailure
from .trace import trace, tracing


class RunManager:
    """Serialize validation and submission while graph execution runs outside the lock."""

    def __init__(self, app: FastAPI, settings: Settings):
        self.app = app
        self.metrics = app.state.telemetry
        self.settings = settings
        self.active: set[str] = set()
        self.errors: dict[str, str] = {}
        self.lock = Lock()
        self.submissions: deque[float] = deque()

    def submit(self, cfg, payload):
        """Reserve capacity under the caller's lock before handing off to a worker."""
        key = cfg["configurable"]["thread_id"]
        if self.settings.celery_broker_url:
            status = self.app.state.task_status
            for prior in tuple(self.active):
                if status.phase(prior) in {"done", "failed"}:
                    self.active.discard(prior)
        if len(self.active) >= 6:
            self.metrics.submissions.labels("busy").inc()
            raise HTTPException(429, "Busy. Please try again shortly.")
        if self.settings.render and not self.settings.demo_mode:
            now = monotonic()
            while self.submissions and self.submissions[0] <= now - 3600:
                self.submissions.popleft()
            if len(self.submissions) >= self.settings.hourly_actions:
                self.metrics.submissions.labels("hourly_limit").inc()
                raise HTTPException(429, "Hourly research limit reached. Please try again later.")
            self.submissions.append(now)
        self.active.add(key)

        if not self.settings.celery_broker_url:
            self.metrics.queued.inc()
        try:
            if self.settings.celery_broker_url:
                from .tasks import enqueue

                token = uuid4().hex
                if not status.reserve(key, token):
                    raise HTTPException(409, "Run already scheduled.")
                try:
                    enqueue(key, payload, token)
                except Exception:
                    status.move(key, token, "queued", "failed")
                    raise HTTPException(503, "Research queue unavailable. Try again.") from None
            else:
                self.app.state.executor.submit(self._work, key, cfg, payload, monotonic())
        except Exception:
            # Submission can fail during shutdown, before the worker owns the slot.
            if not self.settings.celery_broker_url:
                self.metrics.queued.dec()
            self.metrics.submissions.labels("executor_error").inc()
            self.active.discard(key)
            raise
        self.metrics.submissions.labels("accepted").inc()

    def _work(self, key: str, cfg: dict, payload, queued_at: float):
        """Expose only sanitized failures to the polling endpoint."""
        started = monotonic()
        self.metrics.queued.dec()
        self.metrics.queue_time.observe(started - queued_at)
        self.metrics.running.inc()
        error = result = None
        try:
            with tracing(self.app.state.trace, key.split(":")[-1], self.settings):
                trace(
                    "resume" if isinstance(payload, Command) else "start",
                    mode="demo" if self.settings.demo_mode else self.settings.model_name,
                )
                try:
                    result = self.app.state.graph.invoke(payload, cfg)
                except Exception as exc:
                    trace("failed", error=type(exc).__name__)
                    raise
                trace(
                    "paused" if result.get("__interrupt__") else "finished",
                    status=result.get("status"),
                    matches=len(result.get("jobs", {})),
                )
        except ModelFailure as exc:
            error = str(exc)
        except Exception:
            error = "Run failed. Check provider settings and try again."
        finally:
            self.metrics.finished(None if error else result, started)
            with self.lock:
                if error:
                    self.errors[key] = error
                self.active.discard(key)

    def snapshot(self, cfg):
        """Report in-flight work first, then read the durable checkpoint."""
        key = cfg["configurable"]["thread_id"]
        if self.settings.celery_broker_url:
            phase = self.app.state.task_status.phase(key)
            if phase in {"queued", "running"}:
                return {"status": "running"}
            self.active.discard(key)
            if phase == "failed":
                return {"status": "failed", "message": "Research worker failed."}
        elif key in self.active:
            return {"status": "running"}
        if key in self.errors:
            return {"status": "failed", "message": self.errors[key]}
        snap = self.app.state.graph.get_state(cfg)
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
                result = build_brief(values, notes["source"] == "Synthetic demo").model_dump(
                    mode="json"
                )
                result["run_notes"]["retrieved"] = notes["retrieved"]
            return {"status": values["status"], "result": result}
        if snap.next:
            return {"status": "failed", "message": "Execution interrupted. Start a new search."}
        return {k: values[k] for k in ("status", "message") if k in values}
