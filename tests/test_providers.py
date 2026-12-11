from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.models import Plan, Settings
from app.providers import Provider, jobs_tool


@pytest.fixture
def plan():
    return Plan(variants=["Data Analyst", "Analytics Specialist"], location="Bangalore", country="in")


def test_only_permitted_calls(plan):
    model = Mock()
    model.bind_tools.return_value.invoke.return_value = SimpleNamespace(tool_calls=[
        {"name": "unknown", "args": {}},
        {"name": "search_jobs", "args": {"query": "Developer", "page": 1}},
        {"name": "search_jobs", "args": {"query": "Data Analyst", "page": 0}},
        {"name": "search_jobs", "args": {"query": "Data Analyst", "page": 2.0}},
        {"name": "search_jobs", "args": {"query": "Data Analyst", "page": 2}},
    ])
    provider = Provider(Settings(_env_file=None, demo_mode=True))
    provider.demo = False
    provider.llm = model
    assert provider.choose(plan, [], 0) == [{"query": "Data Analyst", "page": 2}]


def test_rate_limit_then_recovery(monkeypatch, plan):
    fetch = Mock(side_effect=[httpx.Response(429, headers={"Retry-After": "1"}),
                              httpx.ReadTimeout("timeout"),
                              httpx.Response(200, json={"results": [{"id": "test"}]})])
    monkeypatch.setattr("app.providers.httpx.get", fetch)
    monkeypatch.setattr("app.providers.time.sleep", lambda delay: None)
    tool = jobs_tool(Settings(_env_file=None, demo_mode=False), plan)
    assert tool.invoke(dict(query="Data Analyst", page=1)) == [{"id": "test"}]
    assert fetch.call_count == 3
    assert fetch.call_args.kwargs["params"]["where"] == plan.location


def test_credentials_failure_is_terminal(monkeypatch, plan):
    fetch = Mock(return_value=httpx.Response(401))
    monkeypatch.setattr("app.providers.httpx.get", fetch)
    tool = jobs_tool(Settings(_env_file=None, demo_mode=False), plan)
    with pytest.raises(RuntimeError, match="401"):
        tool.invoke(dict(query="Data Analyst", page=1))
    assert fetch.call_count == 1
