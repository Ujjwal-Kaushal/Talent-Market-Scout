"""Normalize a provider record and select additional pages within one search window."""

import math
import re
from datetime import UTC, datetime, timedelta

from ..adzuna import MAX_PAGE, PAGE_SIZE
from ..markets import CURRENCIES
from ..models import Plan


def clean(row: dict, plan: Plan, constraints: str) -> dict | None:
    """Strict title screen. Adzuna applies the plan's location filter."""
    title = row["title"].strip()

    def words(s):
        return set(re.findall(r"[\w+#]+", s.casefold().replace("sr.", "senior")))

    def title_matches(query):
        if query.casefold() == "data analyst":
            return re.search(r"\bdata[\s-]+analyst\b", title, re.IGNORECASE)
        return words(query) <= words(title)

    if not any(title_matches(q) for q in plan.variants):
        return None
    description = str(row.get("description") or "")[:2000]
    if "remote" in constraints.lower() and "remote" not in (title + description).lower():
        return None
    date = datetime.fromisoformat(row["created"].replace("Z", "+00:00"))
    elapsed = datetime.now(UTC) - date
    # The India feed can return live ads timestamped several hours ahead.
    # Bound the exception and retain the source timestamp for auditing.
    ahead = elapsed < timedelta(0)
    if ahead and (plan.country != "in" or elapsed < -timedelta(hours=6)):
        return None
    age = max(0, elapsed.days)
    if age >= plan.days or not row["id"]:
        return None

    def amount(key):
        try:
            value = float(row.get(key))
            if math.isfinite(value) and value > 0:
                return value
        except (TypeError, ValueError):
            pass
        return None

    return dict(
        id=str(row["id"]),
        title=title,
        description=description,
        location=(row.get("location") or {}).get("display_name", ""),
        employer=(row.get("company") or {}).get("display_name", ""),
        posted=date.date().isoformat(),
        age=age,
        url=row.get("redirect_url", ""),
        source_created=row["created"],
        timestamp_ahead=ahead,
        low=amount("salary_min"),
        high=amount("salary_max"),
        disclosed=row.get("salary_is_predicted") in (0, "0", False),
        period=row.get("period", "annual"),
        currency=CURRENCIES[plan.country],
    )


MAX_PAGES_PER_ROUND = 6


def next_sample(plan: Plan, log: list[dict], jobs: dict, attempt: int) -> dict | None:
    """Spend a bounded page budget within the same approved search round."""
    current = [e for e in log if e["attempt"] == attempt]
    if not current or len(current) >= MAX_PAGES_PER_ROUND:
        return None
    ages = [j["age"] for j in jobs.values()]
    narrow = plan.days > 1 and (not ages or max(ages) - min(ages) < plan.days // 2)
    short = len(jobs) < plan.target
    if not short and not narrow:
        return None
    window = [e for e in log if e["days"] == plan.days]
    # Never change the title or the date window here. Relevance ordering
    # can reach older ads even when date-sorted pages all come from today.
    titles = list(dict.fromkeys(e["query"] for e in current if e.get("fetched") == PAGE_SIZE))
    for order in ["relevance", "date"] if narrow else ["date", "relevance"]:
        for title in titles:
            pages = [e for e in window if e["query"] == title and e.get("order", "date") == order]
            if any(
                e.get("failed") or e.get("fetched", 0) < PAGE_SIZE or e.get("repeated")
                for e in pages
            ):
                continue
            if not short and (order == "date" or len(pages) >= 2):
                continue
            used = {e["page"] for e in pages}
            for page in range(1, MAX_PAGE + 1):
                if page not in used:
                    return dict(query=title, page=page, order=order)
    return None
