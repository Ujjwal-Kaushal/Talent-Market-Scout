"""Cache compact report summaries alongside their authoritative checkpoints."""

import json
import sqlite3
from contextlib import closing, contextmanager

from .presentation import report_identity


@contextmanager
def connection(pool, directory):
    if pool is not None:
        with pool.connection() as db, db.transaction():
            yield db
    else:
        with closing(sqlite3.connect(directory / "runs.sqlite")) as db, db:
            db.row_factory = sqlite3.Row
            yield db


def setup_history(pool, directory):
    with connection(pool, directory) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS scout_history (
            thread_id TEXT PRIMARY KEY, checkpoint_id TEXT NOT NULL, summary TEXT
        )""")


def list_reports(state, directory, uid):
    # Only root checkpoints under the authenticated account's UUID belong here.
    prefix = uid + ":"
    param = "%s" if state.pool is not None else "?"
    with connection(state.pool, directory) as db:
        rows = db.execute(
            f"""
            SELECT latest.thread_id, latest.checkpoint_id, h.summary,
                   h.checkpoint_id AS cached_id
            FROM (
                SELECT thread_id, MAX(checkpoint_id) AS checkpoint_id
                FROM checkpoints WHERE checkpoint_ns = '' AND thread_id LIKE {param}
                GROUP BY thread_id
            ) latest LEFT JOIN scout_history h USING (thread_id)
            ORDER BY latest.checkpoint_id DESC
        """,
            (prefix + "%",),
        ).fetchall()

    # Release the connection before LangGraph borrows one. A changed checkpoint
    # invalidates the cache, including empty entries for paused runs.
    reports, updates = [], []
    for row in rows:
        key = row["thread_id"]
        if row["checkpoint_id"] == row["cached_id"]:
            if row["summary"]:
                reports.append(json.loads(row["summary"]))
            continue
        snap = state.graph.get_state({"configurable": {"thread_id": key}})
        result = snap.values.get("result")
        summary = None
        if result:
            notes = result["run_notes"]
            run = key.removeprefix(prefix)
            identity = report_identity(notes, run)
            summary = dict(
                run_id=run,
                role=identity["role"],
                location=identity["location"],
                retrieved=notes["retrieved"],
                analysed=notes["analysed"],
                days=notes["plans"][-1]["days"],
                demo=notes["source"] == "Synthetic demo",
            )
            reports.append(summary)
        updates.append((key, row["checkpoint_id"], json.dumps(summary) if summary else None))

    if updates:
        with connection(state.pool, directory) as db, closing(db.cursor()) as cursor:
            cursor.executemany(
                f"""
                INSERT INTO scout_history (thread_id, checkpoint_id, summary)
                VALUES ({param}, {param}, {param})
                ON CONFLICT(thread_id) DO UPDATE SET
                    checkpoint_id = excluded.checkpoint_id, summary = excluded.summary
                WHERE scout_history.checkpoint_id < excluded.checkpoint_id
            """,
                updates,
            )
    return reports
