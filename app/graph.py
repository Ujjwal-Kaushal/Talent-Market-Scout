"""LangGraph entry points, stable checkpoint node names and conditional routes."""

from functools import partial

from langgraph.graph import END, START, StateGraph

from .markets import MARKETS
from .models import State
from .providers import Provider
from .trace import trace
from .workflow.analysis import analyse, dispatch, empty, report
from .workflow.intake import clarify, clarity, intake, plan, review
from .workflow.search import broaden, choose, enough, fetch


def start(s: State) -> str:
    """A continuation has a log, a date rerun has a plan, and a new run has neither."""
    if s.get("log"):
        return "broaden"
    return "plan" if "plan" in s else "intake"


def after_plan(s: State) -> str:
    route = "review" if s["review"] else "choose"
    trace("graph.route", node="plan", next_node=route)
    return route


def build_graph(provider: Provider, saver, store, telemetry=None):
    """Bind shared dependencies without serializing them into graph state."""
    graph = StateGraph(State)

    def register(name, action):
        if telemetry is None:
            graph.add_node(name, action)
            return
        timer = telemetry.nodes.labels(name)

        def measured(state):
            with timer.time():
                return action(state)

        graph.add_node(name, measured)

    for node in (intake, plan, choose, fetch, analyse, report, empty):
        register(node.__name__, partial(node, provider=provider))
    for node in (clarify, review, broaden):
        register(node.__name__, node)
    # Keep the split checkpoint separate from the Send-based routing decision.
    register("split", lambda s: {})
    register(
        "unresolved",
        lambda s: dict(
            status="insufficient", message="Please start again with a specific role and location."
        ),
    )
    register(
        "unsupported",
        lambda s: dict(
            status="insufficient",
            message="This country is outside our Adzuna search coverage. Supported countries include "
            + ", ".join(sorted(name for name, _ in MARKETS.values()))
            + ".",
        ),
    )
    graph.add_conditional_edges(START, start, ["plan", "intake", "broaden"])
    graph.add_conditional_edges("intake", clarity, ["clarify", "plan", "unresolved", "unsupported"])
    graph.add_edge("clarify", "intake")
    graph.add_conditional_edges("plan", after_plan, ["review", "choose"])
    graph.add_conditional_edges(
        "review", lambda s: END if s.get("status") == "cancelled" else "choose", [END, "choose"]
    )
    graph.add_conditional_edges(
        "choose", lambda s: "fetch" if s["calls"] else "split", ["fetch", "split"]
    )
    graph.add_conditional_edges("fetch", enough, ["broaden", "split"])
    graph.add_edge("broaden", "choose")
    graph.add_conditional_edges("split", dispatch, ["analyse", "empty"])
    graph.add_edge("analyse", "report")
    for name in ("report", "empty", "unresolved", "unsupported"):
        graph.add_edge(name, END)
    return graph.compile(checkpointer=saver, store=store)
