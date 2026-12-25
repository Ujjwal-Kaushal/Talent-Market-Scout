import pytest
from fastapi.testclient import TestClient

from app import demo
from app.main import create_app

from .helpers import wait


def register(client):
    from uuid import uuid4

    response = client.post(
        "/auth/signup",
        json={
            "company": "Example",
            "email": f"{uuid4().hex}@example.com",
            "password": "a long test password",
        },
    )
    assert response.status_code == 201


def test_render_live_requires_database(settings, tmp_path):
    settings.render = True
    settings.demo_mode = False
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        create_app(settings, tmp_path)


def test_render_submission_limit(settings, tmp_path, monkeypatch):
    settings.render = True
    settings.hourly_actions = 1
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as client:
        register(client)
        assert client.get("/healthz").json() == {"ok": True, "demo": True}
        # Exercise admission control without dispatching a live provider request.
        monkeypatch.setattr(client.app.state.executor, "submit", lambda *args: None)
        settings.demo_mode = False
        query = {"text": "Registered Nurse, Texas"}
        assert client.post("/runs", json=query).is_success
        assert client.post("/runs", json=query).status_code == 429
        assert client.get("/healthz").is_success


def test_report_presentation_and_exports(settings, tmp_path):
    from app.presentation import report_identity

    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        register(c)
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
        register(c)
        run = c.post("/runs", json={"text": "test-only, Hyderabad"}).json()["run_id"]
        path = "/runs/" + run
        loaded = wait(c, path)
        assert loaded["status"] == "completed"
        download = c.get(path + "/brief?format=json")
        assert loaded["result"] == download.json()
        assert download.headers["content-type"] == "application/json"
        assert '\n  "evidence": {\n    "' in download.text
        assert loaded["markdown"] == c.get(path + "/brief?format=md").text
    log = (tmp_path / "scout.log").read_text(encoding="utf-8")
    assert "test-only" not in log and "[redacted]" in log
    events = [json.loads(line) for line in log.splitlines()]
    assert any(e.get("reason") == "Target reached" and e["retries_used"] == 0 for e in events)
    assert all(e["run"] == run[:10] for e in events)


def test_empty_search_has_downloadable_run_notes(tmp_path, settings, monkeypatch):
    monkeypatch.setattr(demo, "fixtures", lambda plan, page: [])
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        register(c)
        run = c.post("/runs", json={"text": "Software Engineer, Delhi"}).json()["run_id"]
        path = f"/runs/{run}"
        loaded = wait(c, path)
        assert loaded["status"] == "insufficient"
        report = c.get(path + "/brief?format=json").json()
        assert loaded["result"] == report
        assert loaded["markdown"] == c.get(path + "/brief?format=md").text
        assert report["run_notes"]["analysed"] == 0
        assert report["run_notes"]["retries"] == 2
        assert "hiring_outlook" not in report
        text = c.get(path + "/brief?format=md").text
        assert "No matching ads" in text and "Both retries used" in text
        log = (tmp_path / "scout.log").read_text(encoding="utf-8")
        assert log.count('"event": "search.broaden"') == 2
        assert "Retry limit reached" in log


def test_continue_partial_report_once_per_parent(tmp_path, settings, monkeypatch):
    original = demo.fixtures

    def limited(plan, page):
        if page == 2:
            raise RuntimeError("Rate limited")
        yield from list(original(plan, page))[:2]

    monkeypatch.setattr(demo, "fixtures", limited)
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        register(c)
        start = c.post("/runs", json={"text": "Data Scientist, Hyderabad"}).json()
        parent = "/runs/" + start["run_id"]
        before = wait(c, parent)["result"]
        assert before["run_notes"]["retries"] == 0 and len(before["evidence"]) == 2
        monkeypatch.setattr(demo, "fixtures", original)
        child = c.post(parent + "/retry").json()["run_id"]
        assert c.post(parent + "/retry").json()["run_id"] == child
        path = "/runs/" + child
        result = wait(c, path)["result"]
        assert result["run_notes"]["retries"] == 2
        assert len(result["evidence"]) == 14
        assert before["evidence"].keys() <= result["evidence"].keys()
        assert c.get(parent + "/brief").json() == before
        assert c.get(parent).json()["retry_run_id"] == child
        assert c.post(path + "/retry").status_code == 409
        assert c.post(parent + "/retry").json()["run_id"] == child
        c.cookies.clear()
        register(c)
        assert c.post(parent + "/retry").status_code == 404


def test_restart_and_resume(tmp_path, settings):
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        register(c)
        assert c.get("/").is_success
        c.put("/preferences", json={"currency": "INR"})
        assert c.get("/preferences").json()["currency"] == "INR"
        run = c.post("/runs", json={"text": "Engineer, Texas", "review": True}).json()["run_id"]
        path = f"/runs/{run}"
        pause = wait(c, path)
        cookies = c.cookies
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as c:
        register(c)
        assert c.get(path).status_code == 404
        c.cookies.update(cookies)
        assert c.get("/preferences").json()["currency"] == "INR"
        c.put("/preferences", json={"currency": None})
        assert c.get("/preferences").json()["currency"] is None
        assert c.get(path).json() == pause
        answer = dict(action="answer", id=pause["id"], answers=["Software Engineer", "Austin"])
        assert c.post(path + "/resume", json=answer).status_code == 202
        assert c.post(path + "/resume", json=answer).status_code == 409
        review = wait(c, path)
        edited = dict(review["plan"], target=20)
        c.post(path + "/resume", json=dict(action="approve", id=review["id"], plan=edited))
        assert wait(c, path)["status"] == "completed"
        assert c.get(path + "/brief").json()["run_notes"]["plans"][-1]["target"] == 20
        assert "Synthetic" in c.get(path + "/brief?format=md").text
        original = c.get(path + "/brief").json()
        for invalid in [0, 91, 2.5]:
            assert c.post(path + "/rerun", json={"days": invalid}).status_code == 422
        response = c.post(path + "/rerun", json={"days": 7})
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
        assert c.get(path + "/brief").json() == original
        c.cookies.clear()
        register(c)
        assert c.post(path + "/rerun", json={"days": 7}).status_code == 404


def test_browser_assets(settings, tmp_path):
    """Check the deployed paths and MIME types required by native JS modules."""
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as client:
        register(client)
        html = client.get("/").text
        assert "/static/app.js" in html and "/static/styles.css" in html
        for asset in ("app.js", "dom.js", "report.js", "styles.css"):
            response = client.get("/static/" + asset)
            assert response.status_code == 200
            expected = "javascript" if asset.endswith(".js") else "text/css"
            assert expected in response.headers["content-type"]
