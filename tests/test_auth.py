from fastapi.testclient import TestClient

from app.main import create_app

from .helpers import wait

USER = {"email": "Owner@example.com", "password": "test password for this account"}
BASE = "https://testserver"


def test_account_persistence_and_isolation(settings, tmp_path):
    with TestClient(create_app(settings, tmp_path), base_url=BASE) as client:
        assert client.get("/").url.path == "/login"
        assert client.get("/signup").is_success
        assert client.get("/preferences").status_code == 401
        assert client.post("/runs", json={"text": "Engineer, Texas"}).status_code == 401
        data = dict(USER, company="Scout Labs")
        assert client.post("/auth/signup", json=data).status_code == 201
        assert client.get("/auth/me").json() == {
            "company": "Scout Labs",
            "email": "owner@example.com",
        }
        client.put("/preferences", json={"currency": "USD"})
        run = client.post("/runs", json={"text": "Data Analyst, Bangalore"}).json()["run_id"]
        path = "/runs/" + run
        report = wait(client, path)["result"]
        cookie = client.cookies.get("scout_session")
        assert client.post("/auth/logout").is_success
        assert client.get(path).status_code == 401
        client.cookies.set("scout_session", cookie)
        assert client.get(path).status_code == 401
        client.cookies.clear()
        assert (
            client.post("/auth/signup", json=dict(data, email="owner@example.com")).status_code
            == 409
        )
        assert client.post("/auth/signup", json=dict(data, email="other@example.com")).is_success
        assert client.get(path + "/brief").status_code == 404
        assert client.get("/preferences").json()["currency"] is None
    with TestClient(create_app(settings, tmp_path), base_url=BASE) as client:
        assert client.post("/auth/login", json=dict(USER, email="owner@example.com")).is_success
        assert client.get("/preferences").json()["currency"] == "USD"
        assert client.get(path + "/brief").json() == report


def test_workspace_and_browser_logout(settings, tmp_path):
    with TestClient(create_app(settings, tmp_path), base_url=BASE) as client:
        client.post("/auth/signup", json=dict(USER, company="Scout Labs"))
        page = client.get("/").text
        assert 'action="/auth/logout" method="post"' in page
        assert "/static/workspace.css" in page
        assert client.get("/static/app.js").headers["cache-control"] == "no-cache"
        assert ["India", "INR"] in client.get("/markets").json()
        response = client.post(
            "/auth/logout", headers={"Accept": "text/html", "Origin": BASE}, follow_redirects=False
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/login"
        assert client.get("/").url.path == "/login"
        assert client.get("/auth/me").status_code == 401


def test_signup_password_boundary(settings, tmp_path):
    with TestClient(create_app(settings, tmp_path), base_url=BASE) as client:
        data = dict(USER, company="Scout Labs", password="aB12345")
        assert client.post("/auth/signup", json=data).status_code == 422
        data["password"] += "6"
        assert client.post("/auth/signup", json=data).status_code == 201
        client.post("/auth/logout")
        assert client.post("/auth/login", json=dict(USER, password=data["password"])).is_success


def test_auth_validation_and_throttling(settings, tmp_path):
    with TestClient(create_app(settings, tmp_path), base_url=BASE) as client:
        data = dict(USER, company="Scout Labs")
        assert (
            client.post(
                "/auth/signup", json=data, headers={"Origin": "https://other.example"}
            ).status_code
            == 403
        )
        for invalid in ({"email": "bad"}, {"password": "short"}, {"company": "   "}):
            response = client.post("/auth/signup", json=data | invalid)
            assert response.status_code == 422
            assert USER["password"] not in response.text
        assert client.post("/auth/signup", json=data).is_success
        client.post("/auth/logout")
        wrong = client.post("/auth/login", json=dict(USER, password="incorrect"))
        unknown = client.post("/auth/login", json=dict(USER, email="unknown@example.com"))
        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json()
        for _ in range(7):
            response = client.post("/auth/signup", json=dict(data, password="short"))
        assert response.status_code == 429
        assert client.get("/healthz").is_success
