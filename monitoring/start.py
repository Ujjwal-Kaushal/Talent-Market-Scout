"""Start the local monitoring stack and one FastAPI worker from the project root."""

import argparse
import os
import secrets
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--demo", action="store_true", help="Use synthetic data and isolated SQLite"
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    directory = root / ".local" / "monitoring"
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("token", "admin_password"):
        path = directory / name
        if not path.exists():
            path.write_text(secrets.token_urlsafe(32), encoding="ascii")
    subprocess.run(
        ["docker", "compose", "-f", "monitoring/compose.yaml", "up", "-d"],
        cwd=root,
        check=True,
    )
    os.environ["METRICS_TOKEN"] = (directory / "token").read_text().strip()
    if args.demo:
        os.environ.update(DEMO_MODE="true", DATABASE_URL="", RENDER="false")
        os.environ["PYTHONPATH"] = str(root)
    print("Grafana: http://127.0.0.1:3000  admin password in .local/monitoring/admin_password")
    subprocess.run(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=directory if args.demo else root,
        check=True,
    )


if __name__ == "__main__":
    main()
