from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.adzuna import jobs_tool
from app.models import Plan, Settings
from app.providers import ModelFailure, Provider


@pytest.mark.parametrize(
    "code,hint",
    [
        ("404 NOT_FOUND", "MODEL_NAME"),
        ("429 RESOURCE_EXHAUSTED", "quota"),
        ("API_KEY_INVALID", "GOOGLE_API_KEY"),
    ],
)
def test_intake_reports_safe_model_error(code, hint):
    provider = Provider(Settings(_env_file=None, demo_mode=True))
    provider.demo = False
    provider.llm = Mock()
    model = provider.llm.with_structured_output.return_value
    model.invoke.side_effect = RuntimeError(code + " sensitive-details")
    with pytest.raises(ModelFailure, match=hint) as error:
        provider.intake("Software Engineer, Delhi", [])
    assert "sensitive-details" not in str(error.value)
    assert model.invoke.call_count == 1


@pytest.fixture
def plan():
    return Plan(
        variants=["Data Analyst", "Analytics Specialist"], location="Bangalore", country="in"
    )


@pytest.mark.parametrize("first", [TimeoutError(), SimpleNamespace(tool_calls=[{"args": None}])])
def test_planning_recovers_before_fetch(plan, first):
    provider = Provider(Settings(_env_file=None, demo_mode=True))
    provider.demo = False
    provider.llm = Mock()
    invoke = provider.llm.bind_tools.return_value.invoke
    args = {"query": "Data Analyst", "page": 1}
    invoke.side_effect = [
        first,
        SimpleNamespace(tool_calls=[{"name": "search_jobs", "args": args}]),
    ]
    assert provider.choose(plan, [], 0) == [args]
    assert invoke.call_count == 2


@pytest.mark.parametrize(
    "error,limit", [(TimeoutError("private"), 2), (RuntimeError("429 private"), 1)]
)
def test_planning_failure_is_bounded_and_safe(plan, error, limit):
    provider = Provider(Settings(_env_file=None, demo_mode=True))
    provider.demo = False
    provider.llm = Mock()
    invoke = provider.llm.bind_tools.return_value.invoke
    invoke.side_effect = error
    with pytest.raises(ModelFailure) as exc:
        provider.choose(plan, [], 0)
    assert "private" not in str(exc.value)
    assert invoke.call_count == limit


def test_only_permitted_calls(plan):
    model = Mock()
    model.bind_tools.return_value.invoke.return_value = SimpleNamespace(
        tool_calls=[
            {"name": "unknown", "args": {}},
            {"name": "search_jobs", "args": {"query": "Developer", "page": 1}},
            {"name": "search_jobs", "args": {"query": "Data Analyst", "page": 0}},
            {"name": "search_jobs", "args": {"query": "Data Analyst", "page": 2.0}},
            {"name": "search_jobs", "args": {"query": "Data Analyst", "page": 2}},
        ]
    )
    provider = Provider(Settings(_env_file=None, demo_mode=True))
    provider.demo = False
    provider.llm = model
    assert provider.choose(plan, [], 0) == [{"query": "Data Analyst", "page": 2}]


def test_location_suffix_is_normalized_only_for_approved_scope():
    plan = Plan(
        variants=["Software Engineer", "Software Developer"], location="Delhi", country="in"
    )
    provider = Provider(Settings(_env_file=None, demo_mode=True))
    provider.demo = False
    provider.llm = Mock()
    agent = provider.llm.bind_tools.return_value
    agent.invoke.return_value = SimpleNamespace(
        tool_calls=[
            {"name": "search_jobs", "args": {"query": title, "page": page}}
            for title, page in [
                ("Software Engineer in Delhi", 1),
                ("Software Engineer", 1),
                ("software engineer Delhi", 2),
                ("Software Engineer, Delhi", 3),
                ("Software Engineer Mumbai", 4),
                ("Systems Engineer Delhi", 4),
                ("Software Developer Delhi", 4),
            ]
        ]
    )
    assert provider.choose(plan, [], 0) == [
        dict(query="Software Engineer", page=page) for page in (1, 2, 3)
    ]
    assert "Delhi" not in agent.invoke.call_args.args[0]


@pytest.mark.parametrize(
    "location", ["India", "PAN india", "Pan-India", "All India", "Across India"]
)
def test_india_nationwide_search(monkeypatch, plan, location):
    plan.location = location
    plan.target = 200
    fetch = Mock(return_value=httpx.Response(200, json={"results": []}))
    monkeypatch.setattr("app.adzuna.httpx.get", fetch)
    tool = jobs_tool(Settings(_env_file=None, demo_mode=False), plan)
    tool.invoke(dict(query="Data Analyst", page=1))
    assert "/jobs/in/search/1" in fetch.call_args.args[0]
    assert "where" not in fetch.call_args.kwargs["params"]
    assert plan.target == 200


@pytest.mark.parametrize(
    "code,place",
    [
        ("at", "Vienna"),
        ("be", "Brussels"),
        ("br", "São Paulo"),
        ("ch", "Zurich"),
        ("mx", "Mexico City"),
        ("nz", "Auckland"),
        ("pl", "Warsaw"),
        ("sg", "Singapore"),
        ("za", "Cape Town"),
    ],
)
def test_new_adzuna_markets(monkeypatch, plan, code, place):
    from app.markets import MARKETS

    fetch = Mock(return_value=httpx.Response(200, json={"results": []}))
    monkeypatch.setattr("app.adzuna.httpx.get", fetch)
    plan.country = code
    for location in (MARKETS[code][0], place):
        plan.location = location
        tool = jobs_tool(Settings(_env_file=None, demo_mode=False), plan)
        tool.invoke(dict(query="Data Analyst", page=1))
        assert f"/jobs/{code}/search/1" in fetch.call_args.args[0]
        expected = None if location == MARKETS[code][0] else location
        assert fetch.call_args.kwargs["params"].get("where") == expected


def test_rate_limit_then_recovery(monkeypatch, plan):
    fetch = Mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.ReadTimeout("timeout"),
            httpx.Response(200, json={"results": [{"id": "test"}]}),
        ]
    )
    monkeypatch.setattr("app.adzuna.httpx.get", fetch)
    monkeypatch.setattr("app.adzuna.time.sleep", lambda delay: None)
    tool = jobs_tool(Settings(_env_file=None, demo_mode=False), plan)
    assert tool.invoke(dict(query="Data Analyst", page=1)) == [{"id": "test"}]
    assert fetch.call_count == 3
    assert fetch.call_args.kwargs["params"]["where"] == plan.location


def test_credentials_failure_is_terminal(monkeypatch, plan):
    fetch = Mock(return_value=httpx.Response(401))
    monkeypatch.setattr("app.adzuna.httpx.get", fetch)
    tool = jobs_tool(Settings(_env_file=None, demo_mode=False), plan)
    with pytest.raises(RuntimeError, match="401"):
        tool.invoke(dict(query="Data Analyst", page=1))
    assert fetch.call_count == 1
