"""Local, bounded diagnostic log. Never log prompts, raw exceptions or HTTP URLs."""

import json
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

_context = ContextVar("scout_trace", default=None)


def open_trace(path: Path):
    logger = logging.Logger("scout.trace", logging.INFO)
    logger.addHandler(
        RotatingFileHandler(path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    )
    return logger


@contextmanager
def tracing(logger, run, settings):
    secrets = (
        settings.google_api_key,
        settings.adzuna_app_key,
        settings.adzuna_app_id,
        settings.database_url,
        settings.session_secret,
    )
    token = _context.set((logger, run[:10], secrets))
    try:
        yield
    finally:
        _context.reset(token)


def trace(event, **fields):
    ctx = _context.get()
    if not ctx:
        return
    logger, run, secrets = ctx

    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, str):
            for secret in secrets:
                if secret:
                    value = value.replace(secret, "[redacted]")
            value = re.sub(r"\S+://\S+|\S+@\S+", "[redacted]", value)
            return value[:200]
        return value

    record = dict(time=datetime.now(UTC).isoformat(timespec="seconds"), run=run, event=event)
    logger.info(json.dumps(record | clean(fields), ensure_ascii=False))
