"""Process-local telemetry. Keep account data and user input out of labels."""

import secrets
from time import monotonic

from fastapi import HTTPException, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

# Fine-grained buckets keep provider and worker P95 values useful.  The upper
# buckets still cover slow external calls and queued research runs.
DURATIONS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1,
    2,
    5,
    10,
    15,
    20,
    30,
    45,
    60,
    90,
    120,
    180,
    240,
    300,
    600,
)


class Telemetry:
    def __init__(self):
        # App factories and tests may create several instances in one process.
        self.registry = CollectorRegistry()
        labels = {"registry": self.registry}
        self.queued = Gauge("scout_queued", "Tasks waiting for a worker", **labels)
        self.running = Gauge("scout_running", "Occupied research workers", **labels)
        self.submissions = Counter(
            "scout_submissions", "Research submission decisions", ["decision"], **labels
        )
        self.outcomes = Counter(
            "scout_invocations", "Graph invocations by outcome", ["outcome"], **labels
        )
        self.queue_time = Histogram(
            "scout_queue_seconds", "Wait before execution", buckets=DURATIONS, **labels
        )
        self.duration = Histogram(
            "scout_execution_seconds", "Worker time per invocation", buckets=DURATIONS, **labels
        )
        self.http = Counter(
            "scout_http_requests",
            "HTTP requests by route and status class",
            ["route", "status"],
            **labels,
        )
        self.postings = Counter("scout_postings", "Postings in generated reports", **labels)
        self.nodes = Histogram(
            "scout_node_seconds",
            "LangGraph node execution including interrupted attempts",
            ["node"],
            buckets=DURATIONS,
            **labels,
        )
        self.provider_calls = Counter(
            "scout_provider_calls",
            "External provider calls by provider, operation and result",
            ["provider", "operation", "result"],
            **labels,
        )
        self.provider_duration = Histogram(
            "scout_provider_call_seconds",
            "External provider call duration",
            ["provider", "operation", "result"],
            buckets=DURATIONS,
            **labels,
        )
        self.provider_retries = Counter(
            "scout_provider_retries",
            "Retries before an external provider call succeeded or failed",
            ["provider", "reason"],
            **labels,
        )
        self.gemini_tokens = Counter(
            "scout_gemini_tokens",
            "Gemini token usage when the provider reports it",
            ["direction"],
            **labels,
        )
        for decision in ("accepted", "busy", "hourly_limit", "executor_error"):
            self.submissions.labels(decision)
        for outcome in ("paused", "completed", "empty", "cancelled", "insufficient", "failed"):
            self.outcomes.labels(outcome)

    def finished(self, result, started):
        self.running.dec()
        self.duration.observe(monotonic() - started)
        if result is None or result.get("status") == "unavailable":
            outcome = "failed"
        elif result.get("__interrupt__"):
            outcome = "paused"
        elif result.get("result"):
            count = result["result"]["run_notes"]["analysed"]
            self.postings.inc(count)
            outcome = "completed" if count else "empty"
        elif result.get("status") == "cancelled":
            outcome = "cancelled"
        else:
            outcome = "insufficient"
        self.outcomes.labels(outcome).inc()


class RequestMetrics:
    def __init__(self, app, telemetry):
        self.app = app
        self.telemetry = telemetry

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/metrics":
            return await self.app(scope, receive, send)
        status = 500

        async def record(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, record)
        finally:
            # Use the route template, never the raw path (which can contain a run ID).
            route = getattr(scope.get("route"), "path", "other")
            self.telemetry.http.labels(route, f"{status // 100}xx").inc()


def install_monitoring(app, token):
    telemetry = Telemetry()
    if token:
        app.add_middleware(RequestMetrics, telemetry=telemetry)

        @app.get("/metrics", include_in_schema=False)
        def metrics(request: Request):
            supplied = request.headers.get("authorization", "").encode()
            if not secrets.compare_digest(supplied, f"Bearer {token}".encode()):
                raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})
            return Response(
                generate_latest(telemetry.registry),
                headers={"Content-Type": CONTENT_TYPE_LATEST, "Cache-Control": "no-store"},
            )

    return telemetry
