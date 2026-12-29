"""Share invocation status between the API and workers alongside graph checkpoints."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path


class TaskStatus:
    def __init__(self, pool, directory: Path):
        self.pool = pool
        self.path = directory / "tasks.sqlite"
        with self.connection() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS scout_tasks "
                         "(thread_id TEXT PRIMARY KEY, invocation TEXT, phase TEXT NOT NULL)")

    @contextmanager
    def connection(self):
        if self.pool:
            with self.pool.connection() as conn:
                yield conn
        else:
            conn = sqlite3.connect(self.path, timeout=10)
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    def query(self, sql, params):
        with self.connection() as conn:
            cursor = conn.execute(sql.replace("?", "%s") if self.pool else sql, params)
            if cursor.description:
                return cursor.fetchone()
            return cursor.rowcount

    def reserve(self, key, token):
        return self.query(
            "INSERT INTO scout_tasks(thread_id, invocation, phase) VALUES (?, ?, 'queued') "
            "ON CONFLICT(thread_id) DO UPDATE SET invocation=excluded.invocation, phase='queued' "
            "WHERE scout_tasks.phase IN ('done','failed')", (key, token))

    def move(self, key, token, old, new):
        return self.query("UPDATE scout_tasks SET phase=? WHERE thread_id=? AND invocation=? "
                          "AND phase=?", (new, key, token, old))

    def phase(self, key):
        row = self.query("SELECT phase FROM scout_tasks WHERE thread_id=?", (key,))
        return (row["phase"] if self.pool else row[0]) if row else None
