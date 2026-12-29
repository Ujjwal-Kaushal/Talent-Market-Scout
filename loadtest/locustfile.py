"""Controlled concurrency workload for the local Scout service.

Run this only against an isolated demo instance or a test account. It creates
research runs, so never point it at production without an explicit test plan.

Example:
    locust -f loadtest/locustfile.py --host http://127.0.0.1:8000 \
      --users 7 --spawn-rate 7 --run-time 3m --headless
"""

import os
import time

from locust import HttpUser, between, task


class ScoutUser(HttpUser):
    wait_time = between(2, 5)
    query = os.getenv("SCOUT_LOAD_QUERY", "Data Analyst, Bangalore")
    email = os.getenv("SCOUT_TEST_EMAIL", "")
    password = os.getenv("SCOUT_TEST_PASSWORD", "")

    def on_start(self):
        if not self.email or not self.password:
            raise RuntimeError("Set SCOUT_TEST_EMAIL and SCOUT_TEST_PASSWORD before running Locust.")
        response = self.client.post(
            "/auth/login",
            json={"email": self.email, "password": self.password},
            name="/auth/login",
        )
        if response.status_code != 200:
            raise RuntimeError(f"Test account login failed with HTTP {response.status_code}.")

    @task
    def complete_research(self):
        submitted = self.client.post(
            "/runs",
            json={"text": self.query, "review": False},
            name="POST /runs",
        )
        if submitted.status_code != 202:
            return
        run = submitted.json()["run_id"]
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            response = self.client.get(f"/runs/{run}", name="GET /runs/{run}")
            if response.status_code != 200:
                return
            body = response.json()
            if body.get("status") not in {"running"}:
                return
            time.sleep(1)
