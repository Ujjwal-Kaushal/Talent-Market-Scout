"""Account storage and revocable sessions, separate from research checkpoints."""

import hashlib
import secrets
import sqlite3
from contextlib import closing, contextmanager
from time import time
from uuid import uuid4

SESSION_SECONDS = 14 * 86400


class Accounts:
    def __init__(self, pool, directory):
        self.pool = pool
        self.path = directory / "accounts.sqlite"
        with self.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS scout_accounts (
                uid TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
                company TEXT NOT NULL, password_hash TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS scout_sessions (
                token_hash TEXT PRIMARY KEY, uid TEXT NOT NULL REFERENCES scout_accounts(uid),
                expires BIGINT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS scout_expiry ON scout_sessions(expires)")

    @contextmanager
    def connection(self):
        if self.pool is not None:
            with self.pool.connection() as db, db.transaction():
                yield db
        else:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                yield db

    def execute(self, db, sql, *values):
        # Both drivers bind parameters. Only placeholder syntax differs.
        return db.execute(sql.replace("?", "%s") if self.pool is not None else sql, values)

    def register(self, email, company, encoded):
        uid = uuid4().hex
        with self.connection() as db:
            inserted = self.execute(
                db,
                """INSERT INTO scout_accounts(uid, email, company, password_hash)
                   VALUES (?, ?, ?, ?) ON CONFLICT(email) DO NOTHING""",
                uid,
                email,
                company,
                encoded,
            )
            return uid if inserted.rowcount else None

    def credentials(self, email):
        with self.connection() as db:
            return self.execute(
                db, "SELECT uid, password_hash FROM scout_accounts WHERE email = ?", email
            ).fetchone()

    def start_session(self, uid):
        token = secrets.token_urlsafe(32)
        now = int(time())
        with self.connection() as db:
            self.execute(db, "DELETE FROM scout_sessions WHERE expires <= ?", now)
            self.execute(
                db,
                "INSERT INTO scout_sessions VALUES (?, ?, ?)",
                digest(token),
                uid,
                now + SESSION_SECONDS,
            )
        return token

    def lookup(self, token):
        if not token:
            return None
        with self.connection() as db:
            return self.execute(
                db,
                """SELECT uid, email, company FROM scout_sessions JOIN scout_accounts USING(uid)
                   WHERE token_hash = ? AND expires > ?""",
                digest(token),
                int(time()),
            ).fetchone()

    def revoke(self, token):
        if token:
            with self.connection() as db:
                self.execute(db, "DELETE FROM scout_sessions WHERE token_hash = ?", digest(token))


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()
