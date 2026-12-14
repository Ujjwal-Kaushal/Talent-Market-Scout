from app import demo
from app.presentation import markdown
from app.providers import Provider
from app.skills import mentions

from .helpers import graph


def test_skill_evidence_from_snippets():
    ad = dict(
        title="Salesforce Data Analyst",
        description="Data quality, reporting and data management. JavaScript, NoSQL.",
    )
    found = mentions(ad, ["Java", "SQL", "Python", "DATA QUALITY"])
    assert found == {
        "Salesforce": "Salesforce",
        "Data quality": "Data quality",
        "Data management": "data management",
        "Reporting": "reporting",
        "JavaScript": "JavaScript",
    }
    assert not mentions(
        dict(title="Data Analyst", description="Reporting to the hiring manager"), []
    )


def test_engineering_aliases_and_boundaries():
    job = dict(
        title="Software Engineer - IAM",
        description=(
            "Objective-C, C++, C#, Node.js, SDLC, software development lifecycle, "
            "Agile methodologies, agile practices, Python and JavaScript"
        ),
    )
    skills = mentions(job, ["C", "SDLC", "Agile practices", "Java"])
    assert set(skills) == {
        "Identity and access management",
        "Objective-C",
        "C++",
        "C#",
        "Node.js",
        "SDLC",
        "Agile",
        "Python",
        "JavaScript",
    }
    assert "C" in mentions(dict(description="C++ and C"), ["C"])


def test_all_skills_in_report_with_five_recommendations(settings, monkeypatch):
    original = demo.fixtures

    def pages(plan, page):
        for job in original(plan, page):
            yield dict(
                job,
                description="Python, Java, Docker, Linux, SDLC, software development lifecycle, SQL, Git",
            )

    monkeypatch.setattr(demo, "fixtures", pages)
    g, cfg = graph(settings)
    brief = g.invoke(dict(text="Data Analyst, Bangalore", review=False), cfg)["result"]
    skills = [i for i in brief["insights"] if i["category"] == "Skills"]
    assert len(skills) == 7 and len(brief["recommendations"]["skills"]) == 5
    assert all(set(i["ids"]) == set(brief["evidence"]) and i["support"] == 50 for i in skills)
    assert "SDLC mentioned in 50 ads" in markdown(brief)


def test_requested_skills_rank_distinct_ads_not_mentions(settings, monkeypatch):
    original = demo.fixtures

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
        return [
            dict(
                id=r["id"],
                skills=["AWS"],
                requested_skills=["Postgres", "PostgreSQL", "Python", "Invented skill"],
            )
            for r in rows
        ]

    monkeypatch.setattr(demo, "fixtures", pages)
    monkeypatch.setattr(Provider, "analyse", classify)
    g, cfg = graph(settings)
    brief = g.invoke(dict(text="Data Analyst, Hyderabad", review=False), cfg)["result"]
    assert [(r["name"], r["support"]) for r in brief["requested_skills"]] == [
        ("PostgreSQL", 3),
        ("Python", 2),
    ]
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
