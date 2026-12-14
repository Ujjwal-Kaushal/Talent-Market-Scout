import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app import providers
from app.graph import build_graph, dispatch
from app.main import create_app
from app.metrics import markdown, midpoint
from app.models import MarketBrief, Settings
from app.providers import Provider
from app.skills import mentions


def test_skill_evidence_from_snippets():
    ad = dict(title="Salesforce Data Analyst", description="Data quality, reporting and data management. JavaScript, NoSQL.")
    found = mentions(ad, ["Java", "SQL", "Python", "DATA QUALITY"])
    assert found == {"Salesforce": "Salesforce", "Data quality": "Data quality",
                     "Data management": "data management", "Reporting": "reporting",
                     "JavaScript": "JavaScript"}
    assert not mentions(dict(title="Data Analyst", description="Reporting to the hiring manager"), [])


def test_engineering_aliases_and_boundaries():
    job = dict(title="Software Engineer - IAM", description=(
        "Objective-C, C++, C#, Node.js, SDLC, software development lifecycle, "
        "Agile methodologies, agile practices, Python and JavaScript"))
    skills = mentions(job, ["C", "SDLC", "Agile practices", "Java"])
    assert set(skills) == {"Identity and access management", "Objective-C", "C++", "C#",
                           "Node.js", "SDLC", "Agile", "Python", "JavaScript"}
    assert "C" in mentions(dict(description="C++ and C"), ["C"])


def test_all_skills_in_report_with_five_recommendations(settings, monkeypatch):
    original = providers.fixtures
    def pages(plan, page):
        for job in original(plan, page):
            yield dict(job, description="Python, Java, Docker, Linux, SDLC, software development lifecycle, SQL, Git")
    monkeypatch.setattr(providers, "fixtures", pages)
    g, cfg = graph(settings)
    brief = g.invoke(dict(text="Data Analyst, Bangalore", review=False), cfg)["result"]
    skills = [i for i in brief["insights"] if i["category"] == "Skills"]
    assert len(skills) == 7 and len(brief["recommendations"]["skills"]) == 5
    assert all(set(i["ids"]) == set(brief["evidence"]) and i["support"] == 50 for i in skills)
    assert "SDLC mentioned in 50 ads" in markdown(brief)


def test_requested_skills_rank_distinct_ads_not_mentions(settings, monkeypatch):
    original = providers.fixtures
    def pages(plan, page):
        for job in original(plan, page):
            i = int(job["id"].split("-")[-1])
            text = "Our company uses AWS."
            if i < 3:
                text += " Must use Postgres and PostgreSQL."
            if i < 2:
                text += " Python preferred."
            yield dict(job, description=text)

    def classify(self, rows):
        return [dict(id=r["id"], skills=["AWS"], requested_skills=[
            "Postgres", "PostgreSQL", "Python", "Invented skill"]) for r in rows]

    monkeypatch.setattr(providers, "fixtures", pages)
    monkeypatch.setattr(Provider, "analyse", classify)
    g, cfg = graph(settings)
    brief = g.invoke(dict(text="Data Analyst, Hyderabad", review=False), cfg)["result"]
    assert [(r["name"], r["support"]) for r in brief["requested_skills"]] == [
        ("PostgreSQL", 3), ("Python", 2)]
    assert brief["recommendations"]["skills"] == ["PostgreSQL", "Python"]
    assert brief["requested_skills"][0]["ids"] == ["demo-0", "demo-1", "demo-2"]
    assert "AWS mentioned in 50 ads" in markdown(brief)
    assert "Most-requested skills" in markdown(brief)
    assert brief["evidence"]["demo-4"]["requested_skills"] == {}


def test_keyword_recovery_when_model_unavailable(settings, monkeypatch):
    def unavailable(self, rows):
        raise RuntimeError("Provider unavailable")
    monkeypatch.setattr(Provider, "analyse", unavailable)
    g, cfg = graph(settings)
    brief = g.invoke(dict(text="Data Analyst, Hyderabad", review=False), cfg)["result"]
    assert brief["run_notes"]["keyword_only"] == 50
    assert brief["run_notes"]["skill_matches"] == 50
    assert brief["evidence"]["demo-0"]["skill_mentions"]["SQL"] == "SQL"
    assert brief["recommendations"]["skills"] == []
    assert brief["requested_skills"] == []


@pytest.fixture
def settings():
    return Settings(_env_file=None, demo_mode=True, database_url="", session_secret="test-only")


def test_render_live_requires_database(settings, tmp_path):
    settings.render = True
    settings.demo_mode = False
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        create_app(settings, tmp_path)


def test_render_submission_limit(settings, tmp_path, monkeypatch):
    settings.render = True
    settings.hourly_actions = 1
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as client:
        client.get("/")
        assert client.get("/healthz").json() == {"ok": True, "demo": True}
        # Exercise admission control without dispatching a live provider request.
        monkeypatch.setattr(client.app.state.executor, "submit", lambda *args: None)
        settings.demo_mode = False
        query = {"text": "Registered Nurse, Texas"}
        assert client.post("/runs", json=query).is_success
        assert client.post("/runs", json=query).status_code == 429
        assert client.get("/healthz").is_success


def graph(settings):
    return build_graph(Provider(settings), InMemorySaver(), None), {"configurable": {"thread_id": uuid4().hex}}


def test_india_clock_skew(settings, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from app.graph import clean
    from app.models import Plan

    now = datetime.now(UTC)
    plan = Plan(variants=["Software Engineer"], country="in", location="India", days=30)
    row = dict(id="sample", title="Custom Software Engineer",
               created=(now + timedelta(hours=3)).isoformat())
    assert clean(row, plan, "any")["age"] == 0
    assert clean(row, plan, "remote") is None
    assert clean(dict(row, title="Sales Manager"), plan, "any") is None
    for delta in (timedelta(hours=6, minutes=1), -timedelta(days=30)):
        assert clean(dict(row, created=(now + delta).isoformat()), plan, "any") is None
    monkeypatch.setattr(providers, "fixtures", lambda plan, page: [row])
    g, cfg = graph(settings)
    result = g.invoke(dict(text="Software Engineer, India", review=False), cfg)["result"]
    assert result["evidence"]["sample"]["source_created"] == row["created"]
    assert any("six hours ahead" in w for w in result["run_notes"]["warnings"])


@pytest.mark.parametrize("case", ["older", "repeated", "filtered"])
def test_adaptive_sampling(settings, monkeypatch, case):
    from datetime import UTC, datetime, timedelta
    import httpx

    provider = Provider(settings)
    provider.demo = False
    settings.demo_mode = False
    provider.intake = lambda *args: providers.Request(role="Software Engineer", location="India", country="in")
    def choose(plan, log, attempt):
        if case != "filtered" and attempt:
            return []
        return [dict(query=plan.variants[attempt], page=1)]
    provider.choose = choose
    provider.analyse = lambda rows: []
    calls = []
    now = datetime.now(UTC)

    def page(url, params, timeout):
        order = params["sort_by"]
        index = int(url.split("/")[-1])
        assert params["max_days_old"] == (60 if params["what"] == "Software Development Engineer" else 30)
        key = (order, index, params["what"])
        assert key not in calls
        calls.append(key)
        older = case == "older" and order == "relevance"
        date = (now - timedelta(days=22 if older else 0)).isoformat()
        prefix = "same" if case == "repeated" else f"{order}-{index}"
        title = "Unrelated" if case == "filtered" else "Software Engineer"
        return httpx.Response(200, json={"results": [
            dict(id=f"{prefix}-{i}", title=title, created=date, salary_is_predicted=1,
                 salary_min=10000, salary_max=20000) for i in range(25)]})

    monkeypatch.setattr(providers.httpx, "get", page)
    g = build_graph(provider, InMemorySaver(), None)
    state = g.invoke(dict(text="Software Engineer, India", review=False),
                     {"configurable": {"thread_id": uuid4().hex}})
    report = state["result"]
    notes = report["run_notes"]
    assert notes["retries"] == (2 if case == "filtered" else 0)
    assert [call[:2] for call in calls[:2]] == [("date", 1), ("relevance", 1)]
    if case == "older":
        assert len(calls) == 2 and len(report["evidence"]) == 50
        assert "2 distinct dates" in markdown(report)
        assert report["recommendations"]["annual_band"] is None
    elif case == "repeated":
        assert len(calls) == 3 and len(report["evidence"]) == 25
        assert notes["attempts"][1]["repeated"]
        assert "1 distinct date " in notes["date_coverage"]
    else:
        assert len(calls) == 18 and not report["evidence"]
        assert [r["fetched"] for r in notes["rounds"]] == [150, 150, 150]


@pytest.mark.parametrize("market", [
    "at:EUR", "au:AUD", "be:EUR", "br:BRL", "ca:CAD", "ch:CHF", "de:EUR",
    "es:EUR", "fr:EUR", "gb:GBP", "in:INR", "it:EUR", "mx:MXN", "nl:EUR",
    "nz:NZD", "pl:PLN", "sg:SGD", "us:USD", "za:ZAR",
])
def test_market_currency_independent_of_preference(settings, market):
    code, currency = market.split(":")
    name = providers.MARKETS[code][0]
    g, cfg = graph(settings)
    state = g.invoke(dict(text=f"Data Analyst, {name}", review=False, preference="INR"), cfg)
    assert state["plan"]["country"] == code
    brief = state["result"]
    assert brief["run_notes"]["currency"] == currency
    assert {a["currency"] for a in brief["evidence"].values()} == {currency}


def test_unsupported_market(settings):
    g, cfg = graph(settings)
    state = g.invoke(dict(text="Civil Engineer, Dubai, UAE", review=False, preference="USD"), cfg)
    assert state["status"] == "insufficient" and "plan" not in state
    assert "outside our Adzuna search coverage" in state["message"]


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


def test_report_presentation_and_exports(settings, tmp_path):
    from app.metrics import report_identity

    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        c.get("/")
        query = "software engineer, hyderabad"
        run = c.post("/runs", json={"text": query}).json()["run_id"]
        path = "/runs/" + run
        loaded = wait(c, path)
        result = loaded["result"]
        notes = result["run_notes"]
        assert notes["request"] == query
        assert result["recommendations"]["title"] == "Software Engineer"
        assert "Software Engineer in Hyderabad, India" in result["summary"]
        md = loaded["markdown"]
        assert md.startswith("# Software Engineer · Hyderabad, India")
        assert md.index("## Recommendations") < md.index("## Run notes") < md.index("## Appendix")
        assert md.index("## Appendix") < md.index("All distinct skill mentions")
        name = loaded["identity"]["filename"]
        assert name == f"software-engineer-hyderabad-india-{notes['retrieved'][:10]}-{run[:10]}"
        for fmt in ("md", "json"):
            response = c.get(path + "/brief?format=" + fmt)
            assert response.headers["content-disposition"] == f'attachment; filename="{name}.{fmt}"'
        notes["plans"][-1].update(location="null", variants=["senior AI/ML engineer"])
        fallback = report_identity(notes, "another-run")
        assert fallback["location"] == "India"
        assert fallback["role"] == "Senior AI/ML Engineer"
        assert "/" not in fallback["filename"]


def test_trace_early_stop_and_redaction(tmp_path, settings):
    import json
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        c.get("/")
        run = c.post("/runs", json={"text": "test-only, Hyderabad"}).json()["run_id"]
        path = "/runs/" + run
        loaded = wait(c, path)
        assert loaded["status"] == "completed"
        download = c.get(path+"/brief?format=json")
        assert loaded["result"] == download.json()
        assert download.headers["content-type"] == "application/json"
        assert '\n  "evidence": {\n    "' in download.text
        assert loaded["markdown"] == c.get(path+"/brief?format=md").text
    log = (tmp_path / "scout.log").read_text(encoding="utf-8")
    assert "test-only" not in log and "[redacted]" in log
    events = [json.loads(line) for line in log.splitlines()]
    assert any(e.get("reason") == "Target reached" and e["retries_used"] == 0 for e in events)
    assert all(e["run"] == run[:10] for e in events)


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
        for i in range((page-1)*25, min(page*25, 225)):
            yield dict(template, id=str(i), description=f"SQL, Postgres, PostgreSQL, team {i}",
                       salary_min=50000+i*100, salary_max=50000+i*100, salary_is_predicted=0)

    original = providers.fixtures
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

    monkeypatch.setattr(providers, "fixtures", pages)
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


def test_one_retry_reaches_target(settings, monkeypatch):
    g, cfg = graph(settings)
    initial = g.invoke(dict(text="Data Analyst, Bangalore", review=True), cfg)
    plan = dict(initial["plan"], target=150)
    # Four initial pages, then two more pages to reach the target.
    original = providers.fixtures
    def pages(plan, page):
        for i in range((page-1)*25, page*25):
            yield dict(next(original(plan, 1)), id=str(i))
    monkeypatch.setattr(providers, "fixtures", pages)
    result = g.invoke(Command(resume=dict(action="approve", plan=plan)), cfg)["result"]
    notes = result["run_notes"]
    assert notes["analysed"] == 150
    assert notes["retries"] == 1
    assert len(notes["rounds"]) == 2
    assert "Retry 2" not in markdown(result)


def test_shortfall_preserves_approval_and_answers(settings, monkeypatch):
    original = providers.fixtures
    def sparse(plan, page):
        # The same ad appears in every page and title variant.
        yield next(original(plan, 1))
    monkeypatch.setattr(providers, "fixtures", sparse)
    g, cfg = graph(settings)
    g.invoke(dict(text="Data, Hyderabad", review=True), cfg)
    review = g.invoke(Command(resume=["Data Analyst"]), cfg)
    edited = dict(review["plan"], variants=["Data Analyst", "Analytics Analyst"], target=50)
    brief = g.invoke(Command(resume=dict(action="approve", plan=edited)), cfg)["result"]
    MarketBrief.model_validate(brief)
    notes = brief["run_notes"]
    assert notes["retries"] == 2 and notes["analysed"] == 1
    assert [r["days"] for r in notes["rounds"]] == [30, 30, 60]
    assert [r["added"] for r in notes["rounds"]] == [1, 0, 0]
    assert notes["rounds"][1]["queries"] == ["Analytics Analyst"]
    assert "Both retries used" in notes["stop_reason"]
    assert all(i["confidence"] == "Low" for i in brief["insights"])
    md = markdown(brief)
    for heading in ("Summary", "Insights", "Recommendations", "Hiring outlook", "Run notes"):
        assert "## " + heading in md
    assert notes["exchanges"][0]["questions"][0] in md
    assert "**Answer** — Data Analyst" in md
    assert "Postings analysed — 1" in md
    assert all(text in md for text in notes["assumptions"])
    assert "Search retries — 2 of 2" in md
    assert "Approved after editing variants." in md
    assert '"attempts":' not in md


def test_unissued_retry_does_not_count(settings, monkeypatch):
    def choose(self, plan, log, attempt):
        if attempt:
            raise providers.ModelFailure("Gemini quota reached.")
        return [dict(query=plan.variants[0], page=1)]
    monkeypatch.setattr(Provider, "choose", choose)
    g, cfg = graph(settings)
    result = g.invoke(dict(text="Data Analyst, Hyderabad", review=False), cfg)["result"]
    notes = result["run_notes"]
    assert notes["analysed"] == 25 and notes["retries"] == 0
    assert notes["plans"][-1]["days"] == 30
    assert "Gemini quota reached." in notes["warnings"]


def test_empty_search_has_downloadable_run_notes(tmp_path, settings, monkeypatch):
    monkeypatch.setattr(providers, "fixtures", lambda plan, page: [])
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        c.get("/")
        run = c.post("/runs", json={"text": "Software Engineer, Delhi"}).json()["run_id"]
        path = f"/runs/{run}"
        loaded = wait(c, path)
        assert loaded["status"] == "insufficient"
        report = c.get(path+"/brief?format=json").json()
        assert loaded["result"] == report
        assert loaded["markdown"] == c.get(path+"/brief?format=md").text
        assert report["run_notes"]["analysed"] == 0
        assert report["run_notes"]["retries"] == 2
        assert "hiring_outlook" not in report
        text = c.get(path+"/brief?format=md").text
        assert "No matching ads" in text and "Both retries used" in text
        log = (tmp_path / "scout.log").read_text(encoding="utf-8")
        assert log.count('"event": "search.broaden"') == 2
        assert "Retry limit reached" in log


def test_partial_page_outage_continues_automatically(settings, monkeypatch):
    original = providers.fixtures

    def flaky(plan, page):
        if page == 2:
            raise providers.PageUnavailable("HTTP 503")
        yield from original(plan, page)

    monkeypatch.setattr(providers, "fixtures", flaky)
    g, cfg = graph(settings)
    result = g.invoke(dict(text="Data Scientist, Hyderabad", review=False), cfg)["result"]
    notes = result["run_notes"]
    assert notes["rounds"][0]["failed"] and notes["rounds"][0]["added"] == 25
    assert notes["retries"] == 2
    assert notes["relevant"] == 37
    assert any("503" in warning for warning in notes["warnings"])


def test_continue_partial_report_once_per_parent(tmp_path, settings, monkeypatch):
    original = providers.fixtures

    def limited(plan, page):
        if page == 2:
            raise RuntimeError("Rate limited")
        yield from list(original(plan, page))[:2]

    monkeypatch.setattr(providers, "fixtures", limited)
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        c.get("/")
        start = c.post("/runs", json={"text": "Data Scientist, Hyderabad"}).json()
        parent = "/runs/" + start["run_id"]
        before = wait(c, parent)["result"]
        assert before["run_notes"]["retries"] == 0 and len(before["evidence"]) == 2
        monkeypatch.setattr(providers, "fixtures", original)
        child = c.post(parent+"/retry").json()["run_id"]
        assert c.post(parent+"/retry").json()["run_id"] == child
        path = "/runs/" + child
        result = wait(c, path)["result"]
        assert result["run_notes"]["retries"] == 2
        assert len(result["evidence"]) == 14
        assert before["evidence"].keys() <= result["evidence"].keys()
        assert c.get(parent+"/brief").json() == before
        assert c.get(parent).json()["retry_run_id"] == child
        assert c.post(path+"/retry").status_code == 409
        assert c.post(parent+"/retry").json()["run_id"] == child
        c.cookies.clear()
        c.get("/")
        assert c.post(parent+"/retry").status_code == 404


def test_pay():
    job = dict(low=10, high=20, disclosed=True, period="hourly")
    assert midpoint(job) == 31200
    assert midpoint(dict(job, period="monthly")) == 180
    assert midpoint(dict(job, disclosed=False)) is None
    assert midpoint(dict(job, high=None)) is None


def test_repeated_campaign_and_percentiles(settings, monkeypatch):
    original = providers.fixtures
    def ads(plan, page):
        for job in original(plan, page):
            repeated = page == 1
            yield dict(job, company={"display_name": "Fleet" if repeated else job["id"]},
                       salary_min=55536 if repeated else 72800,
                       salary_max=55536 if repeated else 72800,
                       salary_is_predicted=False, description="Instant Pay, CDL-A" if repeated else job["description"])
    monkeypatch.setattr(providers, "fixtures", ads)
    g, cfg = graph(settings)
    brief = g.invoke(dict(text="Driver, Chicago", review=False), cfg)["result"]
    dist = brief["compensation"]
    assert (dist["p25"], dist["median"], dist["p75"]) == (55536, 64168, 72800)
    assert "Fleet" in dist["caveat"]
    assert brief["recommendations"]["annual_band"] is None
    assert "Instant pay" not in brief["recommendations"]["skills"]
    assert "25th percentile" in markdown(brief) and "75th percentile" in markdown(brief)
    assert "Fleet" in brief["hiring_outlook"]["explanation"]


def wait(client, path):
    for _ in range(200):
        data = client.get(path).json()
        if data.get("status") != "running":
            return data
        time.sleep(.02)
    pytest.fail("worker did not finish")


def test_restart_and_resume(tmp_path, settings):
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        assert c.get("/").is_success
        c.put("/preferences", json={"currency": "INR"})
        assert c.get("/preferences").json()["currency"] == "INR"
        run = c.post("/runs", json={"text": "Engineer, Texas", "review": True}).json()["run_id"]
        path = f"/runs/{run}"
        pause = wait(c, path)
        cookies = c.cookies
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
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
        original = c.get(path+"/brief").json()
        for invalid in [0, 91, 2.5]:
            assert c.post(path+"/rerun", json={"days": invalid}).status_code == 422
        response = c.post(path+"/rerun", json={"days": 7})
        assert response.status_code == 202
        updated_path = "/runs/" + response.json()["run_id"]
        assert updated_path != path
        updated = wait(c, updated_path)["result"]
        notes = updated["run_notes"]
        assert notes["exchanges"] == original["run_notes"]["exchanges"]
        assert notes["plans"][0] == dict(edited, days=7, expand_dates=False)
        assert all(attempt["days"] == 7 for attempt in notes["attempts"])
        assert all(job["age"] < 7 for job in updated["evidence"].values())
        assert len(updated["evidence"]) < len(original["evidence"])
        assert c.get(path+"/brief").json() == original
        c.cookies.clear()
        c.get("/")
        assert c.post(path+"/rerun", json={"days": 7}).status_code == 404
