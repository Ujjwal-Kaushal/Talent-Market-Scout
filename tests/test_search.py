from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app import adzuna, demo, markets, models, providers
from app.graph import build_graph
from app.models import MarketBrief
from app.presentation import markdown
from app.providers import Provider

from .helpers import graph


def test_india_clock_skew(settings, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.models import Plan
    from app.workflow.postings import clean

    now = datetime.now(UTC)
    plan = Plan(variants=["Software Engineer"], country="in", location="India", days=30)
    row = dict(
        id="sample",
        title="Custom Software Engineer",
        created=(now + timedelta(hours=3)).isoformat(),
    )
    assert clean(row, plan, "any")["age"] == 0
    assert clean(row, plan, "remote") is None
    assert clean(dict(row, title="Sales Manager"), plan, "any") is None
    for delta in (timedelta(hours=6, minutes=1), -timedelta(days=30)):
        assert clean(dict(row, created=(now + delta).isoformat()), plan, "any") is None
    monkeypatch.setattr(demo, "fixtures", lambda plan, page: [row])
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
    provider.intake = lambda *args: models.Request(
        role="Software Engineer", location="India", country="in"
    )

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
        assert params["max_days_old"] == (
            60 if params["what"] == "Software Development Engineer" else 30
        )
        key = (order, index, params["what"])
        assert key not in calls
        calls.append(key)
        older = case == "older" and order == "relevance"
        date = (now - timedelta(days=22 if older else 0)).isoformat()
        prefix = "same" if case == "repeated" else f"{order}-{index}"
        title = "Unrelated" if case == "filtered" else "Software Engineer"
        return httpx.Response(
            200,
            json={
                "results": [
                    dict(
                        id=f"{prefix}-{i}",
                        title=title,
                        created=date,
                        salary_is_predicted=1,
                        salary_min=10000,
                        salary_max=20000,
                    )
                    for i in range(25)
                ]
            },
        )

    monkeypatch.setattr(adzuna.httpx, "get", page)
    g = build_graph(provider, InMemorySaver(), None)
    state = g.invoke(
        dict(text="Software Engineer, India", review=False),
        {"configurable": {"thread_id": uuid4().hex}},
    )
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


@pytest.mark.parametrize(
    "market",
    [
        "at:EUR",
        "au:AUD",
        "be:EUR",
        "br:BRL",
        "ca:CAD",
        "ch:CHF",
        "de:EUR",
        "es:EUR",
        "fr:EUR",
        "gb:GBP",
        "in:INR",
        "it:EUR",
        "mx:MXN",
        "nl:EUR",
        "nz:NZD",
        "pl:PLN",
        "sg:SGD",
        "us:USD",
        "za:ZAR",
    ],
)
def test_market_currency_independent_of_preference(settings, market):
    code, currency = market.split(":")
    name = markets.MARKETS[code][0]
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


def test_one_retry_reaches_target(settings, monkeypatch):
    g, cfg = graph(settings)
    initial = g.invoke(dict(text="Data Analyst, Bangalore", review=True), cfg)
    plan = dict(initial["plan"], target=150)
    # Four initial pages, then two more pages to reach the target.
    original = demo.fixtures

    def pages(plan, page):
        for i in range((page - 1) * 25, page * 25):
            yield dict(next(original(plan, 1)), id=str(i))

    monkeypatch.setattr(demo, "fixtures", pages)
    result = g.invoke(Command(resume=dict(action="approve", plan=plan)), cfg)["result"]
    notes = result["run_notes"]
    assert notes["analysed"] == 150
    assert notes["retries"] == 1
    assert len(notes["rounds"]) == 2
    assert "Retry 2" not in markdown(result)


def test_shortfall_preserves_approval_and_answers(settings, monkeypatch):
    original = demo.fixtures

    def sparse(plan, page):
        # The same ad appears in every page and title variant.
        yield next(original(plan, 1))

    monkeypatch.setattr(demo, "fixtures", sparse)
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


def test_partial_page_outage_continues_automatically(settings, monkeypatch):
    original = demo.fixtures

    def flaky(plan, page):
        if page == 2:
            raise adzuna.PageUnavailable("HTTP 503")
        yield from original(plan, page)

    monkeypatch.setattr(demo, "fixtures", flaky)
    g, cfg = graph(settings)
    result = g.invoke(dict(text="Data Scientist, Hyderabad", review=False), cfg)["result"]
    notes = result["run_notes"]
    assert notes["rounds"][0]["failed"] and notes["rounds"][0]["added"] == 25
    assert notes["retries"] == 2
    assert notes["relevant"] == 37
    assert any("503" in warning for warning in notes["warnings"])
