from app import demo
from app.metrics import midpoint
from app.presentation import markdown

from .helpers import graph


def test_pay():
    job = dict(low=10, high=20, disclosed=True, period="hourly")
    assert midpoint(job) == 31200
    assert midpoint(dict(job, period="monthly")) == 180
    assert midpoint(dict(job, disclosed=False)) is None
    assert midpoint(dict(job, high=None)) is None


def test_repeated_campaign_and_percentiles(settings, monkeypatch):
    original = demo.fixtures

    def ads(plan, page):
        for job in original(plan, page):
            repeated = page == 1
            yield dict(
                job,
                company={"display_name": "Fleet" if repeated else job["id"]},
                salary_min=55536 if repeated else 72800,
                salary_max=55536 if repeated else 72800,
                salary_is_predicted=False,
                description="Instant Pay, CDL-A" if repeated else job["description"],
            )

    monkeypatch.setattr(demo, "fixtures", ads)
    g, cfg = graph(settings)
    brief = g.invoke(dict(text="Driver, Chicago", review=False), cfg)["result"]
    dist = brief["compensation"]
    assert (dist["p25"], dist["median"], dist["p75"]) == (55536, 64168, 72800)
    assert "Fleet" in dist["caveat"]
    assert brief["recommendations"]["annual_band"] is None
    assert "Instant pay" not in brief["recommendations"]["skills"]
    assert "25th percentile" in markdown(brief) and "75th percentile" in markdown(brief)
    assert "Fleet" in brief["hiring_outlook"]["explanation"]
