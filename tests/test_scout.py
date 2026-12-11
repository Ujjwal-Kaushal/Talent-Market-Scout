import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app import providers
from app.graph import build_graph, dispatch
from app.main import create_app
from app.metrics import midpoint
from app.models import Settings
from app.providers import Provider


@pytest.fixture
def settings():
    return Settings(_env_file=None, demo_mode=True, database_url="", session_secret="test-only")


def graph(settings):
    return build_graph(Provider(settings), InMemorySaver(), None), {"configurable": {"thread_id": uuid4().hex}}


def test_clear(settings):
    g, cfg = graph(settings)
    state = g.invoke(dict(text="Data Analyst, Bangalore", review=False), cfg)
    result = state["result"]
    assert len(result["evidence"]) == 50
    assert not result["run_notes"]["exchanges"]
    pg = next(i for i in result["insights"] if "PostgreSQL" in i["finding"])
    assert pg["support"] == 17
    assert all(len(set(i["ids"])) == i["support"] for i in result["insights"])


def test_vague(settings):
    g, cfg = graph(settings)
    g.invoke(dict(text="Engineer, Texas", review=False), cfg)
    for _ in range(2):
        state = g.invoke(Command(resume=["anything", "anything"]), cfg)
    assert state["status"] == "insufficient"
    assert "log" not in state


def test_cancel(settings):
    g, cfg = graph(settings)
    g.invoke(dict(text="Data Analyst, Bangalore", review=True), cfg)
    state = g.invoke(Command(resume={"action": "cancel"}), cfg)
    assert state["status"] == "cancelled" and not state["log"]


@pytest.mark.parametrize("count", [0, 3, 205])
def test_batches_and_shortfall(settings, monkeypatch, count):
    def fake(plan, page):
        for i in range((page-1)*25, min(count, page*25)):
            job = next(providers_original(plan, 1))
            yield dict(job, id=str(i), salary_is_predicted=1)
    providers_original = providers.fixtures
    monkeypatch.setattr(providers, "fixtures", fake)
    g, cfg = graph(settings)
    state = g.invoke(dict(text="Data Analyst, Bangalore", review=True), cfg)
    plan = dict(state["plan"], target=205)
    state = g.invoke(Command(resume=dict(action="approve", plan=plan)), cfg)
    assert state["attempt"] == 2
    assert len(state["jobs"]) == count
    if count:
        assert len(state["batches"]) == len(dispatch(state))
        assert state["result"]["recommendations"]["annual_band"] is None
    else:
        assert state["status"] == "insufficient"


def test_pay():
    job = dict(low=10, high=20, disclosed=True, period="hourly")
    assert midpoint(job) == 31200
    assert midpoint(dict(job, period="monthly")) == 180
    assert midpoint(dict(job, disclosed=False)) is None
    assert midpoint(dict(job, high=None)) is None


def wait(client, path):
    for _ in range(200):
        data = client.get(path).json()
        if data.get("status") != "running":
            return data
        time.sleep(.02)
    pytest.fail("worker did not finish")


def test_restart_and_resume(tmp_path, settings):
    with TestClient(create_app(settings, tmp_path)) as c:
        assert c.get("/").is_success
        c.put("/preferences", json={"currency": "INR"})
        assert c.get("/preferences").json()["currency"] == "INR"
        run = c.post("/runs", json={"text": "Engineer, Texas", "review": True}).json()["run_id"]
        path = f"/runs/{run}"
        pause = wait(c, path)
        cookies = c.cookies
    with TestClient(create_app(settings, tmp_path)) as c:
        c.get("/")
        assert c.get(path).status_code == 404
        c.cookies.update(cookies)
        assert c.get("/preferences").json()["currency"] == "INR"
        c.put("/preferences", json={"currency": None})
        assert c.get("/preferences").json()["currency"] is None
        assert c.get(path).json() == pause
        answer = dict(action="answer", id=pause["id"], answers=["Software Engineer", "Austin"])
        assert c.post(path+"/resume", json=answer).status_code == 202
        assert c.post(path+"/resume", json=answer).status_code == 409
        review = wait(c, path)
        edited = dict(review["plan"], target=20)
        c.post(path+"/resume", json=dict(action="approve", id=review["id"], plan=edited))
        assert wait(c, path)["status"] == "completed"
        assert c.get(path+"/brief").json()["run_notes"]["plans"][-1]["target"] == 20
        assert "Synthetic" in c.get(path+"/brief?format=md").text
