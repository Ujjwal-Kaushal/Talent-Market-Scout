"""Approved job search tool and HTTP transport for Adzuna."""

import time
from time import perf_counter

import httpx
from langchain_core.tools import tool

from . import demo
from .markets import nationwide
from .models import Plan, Settings

PAGE_SIZE = 25
MAX_PAGE = 10


class PageUnavailable(RuntimeError):
    """A transient, page-specific error after transport retries."""


def jobs_tool(settings: Settings, plan: Plan, *, order: str = "date", telemetry=None):
    """Bind credentials and geography outside the model-controlled arguments."""
    if order not in {"date", "relevance"}:
        raise ValueError("Invalid sort order")

    @tool
    def search_jobs(query: str, page: int) -> list[dict]:
        """Fetch ads by exact approved title and page 1 to 10. Location is applied separately."""
        if query not in plan.variants or not 1 <= page <= MAX_PAGE:
            raise ValueError("Outside plan")
        if settings.demo_mode:
            return list(demo.fixtures(plan, page))
        url = f"https://api.adzuna.com/v1/api/jobs/{plan.country}/search/{page}"
        params = dict(
            app_id=settings.adzuna_app_id,
            app_key=settings.adzuna_app_key,
            what=query,
            max_days_old=plan.days,
            results_per_page=PAGE_SIZE,
            sort_by=order,
        )
        # The country endpoint already scopes nationwide searches.
        if not nationwide(plan.location, plan.country):
            params["where"] = plan.location
        return _fetch_page(url, params, telemetry=telemetry)

    return search_jobs


def _fetch_page(url: str, params: dict, *, telemetry=None) -> list[dict]:
    """Retry transient transport errors without spending a search expansion.

    Credentials travel in query parameters. Never include the URL or raw
    HTTP exception in messages returned to the client.
    """
    for attempt in range(3):
        delay = 2**attempt
        status = None
        result = "failure"
        started = perf_counter()
        try:
            response = httpx.get(url, params=params, timeout=10)
            status = response.status_code
            if response.status_code == 200:
                rows = response.json()["results"]
                if not isinstance(rows, list):
                    raise ValueError("Malformed jobs response")
                result = "success"
                return rows
            if response.status_code != 429 and response.status_code < 500:
                raise RuntimeError(f"Jobs service returned HTTP {response.status_code}")
            if response.status_code == 429:
                result = "rate_limited"
                wait = response.headers.get("Retry-After", "")
                if wait and (not wait.isdigit() or int(wait) > 10):
                    break
                delay = max(delay, int(wait or 0))
        except httpx.TransportError:
            result = "failure"
            if telemetry is not None and attempt < 2:
                telemetry.provider_retries.labels("adzuna", "transport").inc()
        finally:
            if telemetry is not None:
                telemetry.provider_calls.labels("adzuna", "search", result).inc()
                telemetry.provider_duration.labels("adzuna", "search", result).observe(
                    perf_counter() - started
                )
        if attempt < 2:
            if telemetry is not None and status is not None and status >= 500:
                telemetry.provider_retries.labels("adzuna", "http_5xx").inc()
            if telemetry is not None and status == 429:
                telemetry.provider_retries.labels("adzuna", "http_429").inc()
            time.sleep(delay)
    if status == 429:
        raise RuntimeError("Jobs service rate limited")
    raise PageUnavailable(f"HTTP {status}" if status else "Connection timeout or network error")
