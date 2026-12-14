"""Follow a local search for a screen recording. Run python -m app.walkthrough first."""

import json
import time
from pathlib import Path

import psycopg

from .models import Settings


def checkpoints(run: str, settings: Settings):
    """Read metadata only. Avoid ambiguous matches on the abbreviated trace ID."""
    if not settings.database_url:
        print("Storage    Local SQLite (no PostgreSQL URL configured)")
        return
    try:
        with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
            conn.read_only = True
            rows = conn.execute(
                """
                SELECT count(DISTINCT thread_id), count(*),
                       max((metadata->>'step')::int), max(checkpoint->>'ts')
                FROM checkpoints
                WHERE checkpoint_ns = '' AND left(split_part(thread_id, ':', 2), 10) = %s
            """,
                (run,),
            ).fetchone()
        threads, count, step, stamp = rows
        if threads == 1:
            print(f"Postgres   {run} | {count} checkpoints | latest step {step} | {stamp}")
        else:
            print("Postgres   No unique thread for this run prefix")
    except psycopg.Error:
        print("Postgres   Metadata unavailable. Check the local database connection.")


def describe(e):
    """Show the model proposal separately from the calls the graph actually executed."""
    match e["event"]:
        case "start":
            return f"Start      {e['run']} | {e['mode']}"
        case "graph.route":
            suffix = f" ({e['batches']} batches)" if "batches" in e else ""
            return f"Route      {e['node']} -> {e['next_node']}{suffix}"
        case "gemini.tool_calls":
            return "Gemini     Proposed " + ", ".join(
                f"{c['name']}({c['query']!r}, page={c['page']!r})" for c in e["calls"]
            )
        case "tool.invoke":
            return (
                f"Execute    {e['tool']}({e['query']!r}, page={e['page']})"
                f" | {e['order']} | {e['source']}"
            )
        case "search.page":
            return f"Results    {e['fetched']} fetched, {e['added']} new, {e['total']} total"
        case "graph.decision":
            return (
                f"Route      fetch -> {e['next_node']} | {e['matches']}/{e['target']}"
                f" | {e['reason']}"
            )
        case "search.broaden":
            return f"Retry      {e['retry']} | {e['days']} days"
        case "finished":
            return f"Finished   {e['status']} | {e['matches']} ads"
        case (
            "paused"
            | "resume"
            | "failed"
            | "search.page_failed"
            | "search.stopped"
            | "analysis.keyword_fallback"
            | "plan.approved"
        ):
            return e["event"]
    return None


def follow(path: Path):
    # Reopen between reads so the server can rotate its log on Windows.
    offset = path.stat().st_size if path.exists() else 0
    print("Ready. Start a new search on the local website. Ctrl+C to stop.", flush=True)
    while True:
        try:
            with path.open("rb") as stream:
                if path.stat().st_size < offset:
                    offset = 0
                stream.seek(offset)
                chunk = stream.read()
            lines = chunk.split(b"\n")[:-1]
            for line in lines:
                offset += len(line) + 1
                yield json.loads(line)
        except FileNotFoundError:
            offset = 0
        time.sleep(0.3)


def main():
    settings = Settings()
    run = None
    for event in follow(Path(".local/scout.log")):
        if not run and event["event"] == "start":
            run = event["run"]
        if not run or event["run"] != run:
            continue
        if line := describe(event):
            print(line, flush=True)
        if event["event"] in {"paused", "finished"}:
            checkpoints(run, settings)
        if event["event"] in {"finished", "failed"}:
            break


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
