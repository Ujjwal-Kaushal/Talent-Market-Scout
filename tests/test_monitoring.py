from threading import Event

from fastapi.testclient import TestClient

from app.main import create_app

from .helpers import wait

HEADERS = {"Authorization": "Bearer local-test-only"}


def test_metrics_private_and_scoped(settings, tmp_path):
    with TestClient(create_app(settings, tmp_path)) as client:
        assert client.get("/metrics").status_code == 404
    settings.metrics_token = "local-test-only"
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as client:
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.post(
            "/auth/signup",
            json=dict(
                company="Example", email="private@example.com", password="a long test password"
            ),
        ).is_success
        run = client.post("/runs", json={"text": "Data Analyst, Bangalore"}).json()["run_id"]
        data = wait(client, "/runs/" + run)
        assert data["result"]["run_notes"]["analysed"]
        response = client.get("/metrics", headers=HEADERS)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        metrics = response.text
        assert 'scout_invocations_total{outcome="completed"} 1.0' in metrics
        assert 'scout_node_seconds_count{node="analyse"}' in metrics
        assert 'route="/runs/{run}"' in metrics
        assert "scout_running 0.0" in metrics
        assert "scout_queued 0.0" in metrics
        for private in (run, "private@example.com", "Bangalore", "local-test-only"):
            assert private not in metrics


def test_queue_saturation_and_recovery(settings, tmp_path, monkeypatch):
    settings.metrics_token = "local-test-only"
    release = Event()
    with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as client:
        client.post(
            "/auth/signup",
            json=dict(
                company="Example", email="queue@example.com", password="another test password"
            ),
        )

        def block(*args):
            release.wait(timeout=10)
            raise RuntimeError("Simulated worker failure")

        monkeypatch.setattr(client.app.state.graph, "invoke", block)

        def submit():
            return client.post("/runs", json={"text": "Data Analyst, Bangalore"})

        try:
            runs = [submit().json()["run_id"] for _ in range(6)]
            assert submit().status_code == 429
            metrics = client.get("/metrics", headers=HEADERS).text
            assert "scout_running 2.0" in metrics
            assert "scout_queued 4.0" in metrics
            assert 'scout_submissions_total{decision="busy"} 1.0' in metrics
        finally:
            release.set()
        for run in runs:
            assert wait(client, "/runs/" + run)["status"] == "failed"
        metrics = client.get("/metrics", headers=HEADERS).text
        assert 'scout_invocations_total{outcome="failed"} 6.0' in metrics
        assert "scout_running 0.0" in metrics
        assert "scout_queued 0.0" in metrics
