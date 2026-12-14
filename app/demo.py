"""Offline examples. Fixtures are synthetic and never sent to external services."""

import re
from datetime import UTC, datetime, timedelta

from .markets import MARKETS
from .models import Plan, Request

DEMO_PLACES = {
    "at": "Vienna",
    "be": "Brussels",
    "br": "São Paulo|Sao Paulo",
    "ch": "Zurich|Zürich|Geneva",
    "mx": "Mexico City",
    "nz": "Auckland|Wellington",
    "pl": "Warsaw",
    "za": "Cape Town|Johannesburg",
    "ae": "Dubai|UAE|United Arab Emirates",
    "in": "Bangalore|Bengaluru|Hyderabad|Mysore|Delhi|Mumbai|Chennai",
    "gb": "London|UK",
    "au": "Sydney",
    "de": "Berlin",
    "ca": "Toronto",
    "fr": "Paris",
    "es": "Madrid",
    "it": "Rome",
    "nl": "Amsterdam",
}


def demo_request(text: str, exchanges: list[dict]) -> Request:
    parts = re.split(r"\s+(?:in|at)\s+|,\s*", text.strip(), maxsplit=1, flags=re.IGNORECASE)
    role, place = parts[0], parts[1] if len(parts) == 2 else ""
    vague = {"", "anything", "any", "engineer", "developer", "unsure", "idk"}
    for turn in exchanges:
        for question, answer in zip(turn["questions"], turn["answers"]):
            if answer.lower() in vague:
                continue
            if "role" in question:
                role = answer
            else:
                place = answer
    questions = []
    if role.lower() in vague:
        questions.append("Which specific role do you need, such as Software Engineer?")
    if not place or place.lower() in {"texas", "anywhere"}:
        questions.append("Which city or region? You can also specify all of Texas.")
    country = next(
        (
            code
            for code, (name, _) in MARKETS.items()
            if re.search(r"\b" + re.escape(name) + r"$", place, re.IGNORECASE)
        ),
        None,
    )
    if not country:
        country = next(
            (
                code
                for code, cities in DEMO_PLACES.items()
                if re.search(rf"\b(?:{cities})\b", place, re.IGNORECASE)
            ),
            "us",
        )
    return Request(role=role, location=place, country=country, questions=questions)


def fixtures(plan: Plan, page: int):
    now = datetime.now(UTC)
    for i in range((page - 1) * 25, min(62, page * 25)):
        salary = (12 + i % 11) * (100000 if plan.country == "in" else 6000)
        yield dict(
            id=f"demo-{i}",
            title=plan.variants[0],
            company={"display_name": f"Sample employer {1 + i % 14}"},
            location={"display_name": plan.location},
            created=(now - timedelta(days=i % 28)).isoformat(),
            salary_min=salary if i % 5 else None,
            salary_max=salary * 1.2,
            salary_is_predicted=i % 4 == 0,
            description="SQL, " + ("Python, AWS" if i % 3 else "Postgres, PostgreSQL"),
        )
