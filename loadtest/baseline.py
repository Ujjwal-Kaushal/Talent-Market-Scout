"""Run a three-minute, seven-client thread-pool benchmark on isolated demo data."""

import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.request import Request, urlopen

from prometheus_client.parser import text_string_to_metric_families


def main():
    root = Path(__file__).resolve().parents[1]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = root / "loadtest" / "results" / stamp
    output.mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    host = f"http://127.0.0.1:{port}"
    password = secrets.token_urlsafe(24)
    token = secrets.token_urlsafe(32)
    email = "baseline@example.com"
    env = dict(os.environ, PYTHONPATH=str(root), DEMO_MODE="true", DATABASE_URL="",
               CELERY_BROKER_URL="", RENDER="false", METRICS_TOKEN=token,
               SESSION_SECRET=secrets.token_hex(32), SCOUT_TEST_EMAIL=email,
               SCOUT_TEST_PASSWORD=password, SCOUT_LOAD_QUERY="Data Analyst, Bangalore")
    with tempfile.TemporaryDirectory() as tmp:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                                   "--port", str(port), "--no-access-log"], cwd=tmp, env=env,
                                  creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        try:
            for _ in range(120):
                if server.poll() is not None:
                    raise RuntimeError("Demo server exited during startup")
                try:
                    with urlopen(host + "/healthz", timeout=2) as response:
                        if json.load(response).get("demo"):
                            break
                except OSError:
                    pass
                time.sleep(0.5)
            else:
                raise RuntimeError("Demo server did not become ready")
            data = json.dumps(dict(email=email, password=password, company="Baseline")).encode()
            with urlopen(Request(host + "/auth/signup", data=data,
                                 headers={"Content-Type": "application/json"}), timeout=10):
                pass
            command = ["uv", "tool", "run", "--from", "locust", "locust", "-f",
                       str(root / "loadtest/locustfile.py"), "--host", host, "--users", "7",
                       "--spawn-rate", "7", "--run-time", "3m", "--headless",
                       "--csv", str(output / "locust"), "--only-summary"]
            load = subprocess.run(command, cwd=tmp, env=env, timeout=600)
            for _ in range(120):
                with urlopen(Request(host + "/metrics", headers={
                    "Authorization": "Bearer " + token}), timeout=10) as response:
                    raw = response.read().decode()
                samples = [s for family in text_string_to_metric_families(raw) for s in family.samples]
                if not any(s.value for s in samples if s.name in {"scout_running", "scout_queued"}):
                    break
                time.sleep(1)
            (output / "metrics.prom").write_text(raw, encoding="utf-8")
            report = dict(mode="demo/threadpool", users=7, workers=2, duration_seconds=180,
                          locust_exit=load.returncode)
            for metric, label in [("scout_submissions_total", "decision"),
                                  ("scout_invocations_total", "outcome")]:
                report[metric] = {s.labels[label]: int(s.value) for s in samples if s.name == metric}
            for metric in ["scout_queue_seconds", "scout_execution_seconds"]:
                buckets = sorted((float(s.labels["le"]), s.value) for s in samples
                                 if s.name == metric + "_bucket")
                rank = buckets[-1][1] * .95
                lower = previous = 0
                for upper, count in buckets:
                    if count >= rank and count > previous:
                        report[metric + "_p95_estimate"] = lower + (upper-lower)*(rank-previous)/(count-previous)
                        break
                    previous, lower = count, upper
            (output / "baseline.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            print(output, report, flush=True)
            return load.returncode
        finally:
            if server.poll() is None:
                server.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
                server.wait(timeout=30)


if __name__ == "__main__":
    sys.exit(main())
