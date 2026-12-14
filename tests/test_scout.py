import pytest
from langgraph.types import Command

from app import demo
from app.models import Request
from app.presentation import markdown
from app.providers import Provider
from app.workflow.analysis import dispatch

from .helpers import graph


def test_clear(settings):
    g, cfg = graph(settings)
    state = g.invoke(dict(text="Data Analyst, Bangalore", review=False), cfg)
    result = state["result"]
    assert result["run_notes"]["retries"] == 0
    assert len(result["run_notes"]["rounds"]) == 1
    assert len(result["run_notes"]["attempts"]) == 2
    assert "No clarification needed." in markdown(result)
    assert len(result["evidence"]) == 50
    assert not result["run_notes"]["exchanges"]
    pg = next(i for i in result["insights"] if "PostgreSQL" in i["finding"])
    assert pg["support"] == 17
    assert all(len(set(i["ids"])) == i["support"] for i in result["insights"])


@pytest.mark.parametrize("review", [True, False])
def test_domain_before_plan(settings, review):
    g, cfg = graph(settings)
    first = g.invoke(dict(text="data, hyderabad", review=review), cfg)
    pause = first["__interrupt__"][0].value
    assert pause["kind"] == "clarify"
    assert len(pause["questions"]) == 1 and "Data Engineer" in pause["roles"]
    assert "plan" not in first and "log" not in first
    second = g.invoke(Command(resume=["Data Engineer"]), cfg)
    assert second["plan"]["variants"][0] == "Data Engineer"
    assert second["plan"]["location"].casefold() == "hyderabad"
    if review:
        assert second["__interrupt__"][0].value["kind"] == "review"
        assert not second["log"]
    else:
        assert second["status"] == "completed"


@pytest.mark.parametrize("query", ["sde, india", "software engineer in PAN India"])
def test_national_request_skips_optional_city(settings, monkeypatch, query):
    def intake(*args):
        return Request(
            role="software engineer",
            location="india",
            country="in",
            currency="null",
            constraints="null",
            questions=[
                "Could you please specify a preferred city or state within India for this software engineer role?"
            ],
        )

    monkeypatch.setattr(Provider, "intake", intake)
    g, cfg = graph(settings)
    state = g.invoke(dict(text=query, review=True), cfg)
    assert state["__interrupt__"][0].value["kind"] == "review"
    assert state["plan"]["location"] == "India"
    assert not state["request"]["currency"] and not state["request"]["constraints"]


def test_national_answer_keeps_role_question(settings, monkeypatch):
    def intake(self, text, exchanges):
        questions = ["Which city or state?"]
        if not exchanges:
            questions.append("Which specific role?")
        return Request(
            role="Software Engineer", location="India", country="in", questions=questions
        )

    monkeypatch.setattr(Provider, "intake", intake)
    g, cfg = graph(settings)
    first = g.invoke(dict(text="SDE", review=True), cfg)
    assert first["__interrupt__"][0].value["kind"] == "clarify"
    second = g.invoke(Command(resume=["India", "Software Engineer"]), cfg)
    assert second["__interrupt__"][0].value["kind"] == "review"
    assert second["plan"]["location"] == "India"
    g, cfg = graph(settings)
    national = g.invoke(dict(text="SDE, India", review=True), cfg)
    assert national["__interrupt__"][0].value["questions"] == ["Which specific role?"]


def test_domain_follow_up(settings):
    g, cfg = graph(settings)
    g.invoke(dict(text="Data in Hyderabad", review=True), cfg)
    retry = g.invoke(Command(resume=["not sure"]), cfg)
    assert retry["__interrupt__"][0].value["kind"] == "clarify"
    final = g.invoke(Command(resume=["Data Scientist"]), cfg)
    assert final["plan"]["variants"][0] == "Data Scientist"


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
        for i in range((page - 1) * 25, min(count, page * 25)):
            job = next(providers_original(plan, 1))
            yield dict(job, id=str(i), salary_is_predicted=1)

    providers_original = demo.fixtures
    monkeypatch.setattr(demo, "fixtures", fake)
    g, cfg = graph(settings)
    state = g.invoke(dict(text="Data Analyst, Bangalore", review=True), cfg)
    plan = dict(state["plan"], target=205)
    state = g.invoke(Command(resume=dict(action="approve", plan=plan)), cfg)
    assert state["attempt"] == 2
    assert len(state["jobs"]) == count
    notes = state["result"]["run_notes"]
    assert notes["retries"] == 2
    assert [r["attempt"] for r in notes["rounds"]] == [0, 1, 2]
    assert sum(r["added"] for r in notes["rounds"]) == count == notes["analysed"]
    assert "Retry 2" in markdown(state["result"])
    if count:
        assert len(state["batches"]) == len(dispatch(state))
        assert state["result"]["recommendations"]["annual_band"] is None
    else:
        assert state["status"] == "insufficient"
        assert "hiring_outlook" not in state["result"]
        assert "No matching ads" in markdown(state["result"])


def test_parallel_225(settings, monkeypatch):
    """Exercise the real graph with synthetic ads and no external API calls."""
    from threading import Barrier, Lock

    def pages(plan, page):
        template = next(original(plan, 1))
        for i in range((page - 1) * 25, min(page * 25, 225)):
            yield dict(
                template,
                id=str(i),
                description=f"SQL, Postgres, PostgreSQL, team {i}",
                salary_min=50000 + i * 100,
                salary_max=50000 + i * 100,
                salary_is_predicted=0,
            )

    original = demo.fixtures
    extract = Provider.analyse
    gate, lock = Barrier(3, timeout=10), Lock()
    active = peak = started = 0

    def observe(self, rows):
        nonlocal active, peak, started
        with lock:
            active += 1
            started += 1
            peak = max(peak, active)
            wait_for_peers = started <= 3
        try:
            if wait_for_peers:
                gate.wait()
            return extract(self, rows)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(demo, "fixtures", pages)
    monkeypatch.setattr(Provider, "analyse", observe)
    g, cfg = graph(settings)
    cfg["max_concurrency"] = 3
    first = g.invoke(dict(text="Data Analyst, Bangalore", review=True), cfg)
    plan = dict(first["plan"], target=225)
    state = g.invoke(Command(resume=dict(action="approve", plan=plan)), cfg)
    brief = state["result"]
    assert peak == 3 and not gate.broken and started == 9
    assert len(state["batches"]) == 9
    assert all(len(b) == 25 for b in state["batches"].values())
    ids = [r["id"] for batch in state["batches"].values() for r in batch]
    assert len(ids) == len(set(ids)) == brief["run_notes"]["analysed"] == 225
    assert brief["run_notes"]["keyword_only"] == 0
    assert set(ids) == set(brief["evidence"])
    assert [brief["compensation"][k] for k in ("p25", "median", "p75")] == [55600, 61200, 66800]
    pg = [i["support"] for i in brief["insights"] if "PostgreSQL" in i["finding"]]
    assert pg == [225]
    print(f"Postings: {len(ids)} | Batches: {started} x 25 | Peak concurrent workers: {peak}")
    print("Merged 225 distinct IDs | PostgreSQL: 225 mentions | Median: INR 61,200")
