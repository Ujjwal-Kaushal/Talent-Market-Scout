"""Fan out bounded model inputs and build one brief after the reducer finishes."""

from langgraph.types import Send

from ..metrics import build_brief
from ..models import State
from ..notes import build_empty
from ..providers import Provider
from ..skills import mentions
from ..trace import trace

BATCH_SIZE = 25


def dispatch(state):
    if not state["jobs"]:
        trace("graph.route", node="split", next_node="empty")
        return "empty"
    rows = list(state["jobs"].values())
    trace(
        "graph.route",
        node="split",
        next_node="analyse",
        batches=len(range(0, len(rows), BATCH_SIZE)),
    )
    return [
        Send("analyse", {"key": str(i), "rows": rows[i : i + BATCH_SIZE]})
        for i in range(0, len(rows), BATCH_SIZE)
    ]


def analyse(batch: dict, *, provider: Provider) -> dict:
    """Return only this batch. The state reducer merges workers by stable offset."""
    rows = batch["rows"]
    try:
        output = provider.analyse(rows)
    except Exception as exc:
        trace("analysis.keyword_fallback", batch=batch["key"], error=type(exc).__name__)
        output = []
    suggestions = {item["id"]: item for item in output}
    accepted = []
    for job in rows:
        key = job["id"]
        observation = suggestions.get(key, {})
        requested = observation.get("requested_skills", [])
        evidence = mentions(job, [*observation.get("skills", []), *requested])
        demand = mentions(job, requested, suggested_only=True)
        accepted.append(
            dict(
                id=key,
                skills=list(evidence),
                mentions=evidence,
                requested=demand,
                fallback=key not in suggestions,
            )
        )
    return {"batches": {batch["key"]: accepted}}


def report(s: State, *, provider: Provider) -> dict:
    brief = build_brief(s, provider.demo)
    return {"result": brief.model_dump(mode="json"), "status": "completed"}


def empty(s: State, *, provider: Provider) -> dict:
    if s["stop"]:
        return dict(
            status="unavailable",
            message=s.get("message", "Search failed. Check provider settings or retry later."),
        )
    report = build_empty(s, provider.demo)
    return dict(
        status="insufficient", message=report.summary, result=report.model_dump(mode="json")
    )
