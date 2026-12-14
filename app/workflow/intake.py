"""Resolve ambiguity and obtain approval before issuing any job searches."""

import re

from langgraph.types import interrupt

from ..markets import MARKETS
from ..models import Plan, Request, State
from ..providers import Provider
from ..trace import trace

ROLE_OPTIONS = {
    "data": ["Data Analyst", "Data Engineer", "Data Scientist", "Data Architect", "BI Analyst"],
    "engineer": ["Software Engineer", "Civil Engineer", "Mechanical Engineer"],
    "developer": ["Frontend Developer", "Backend Developer", "Mobile Developer"],
    "python": ["Python Developer", "Data Engineer", "Automation Engineer"],
    "marketing": ["Marketing Manager", "Marketing Analyst", "SEO Specialist"],
    "finance": ["Financial Analyst", "Accountant", "Finance Manager"],
}


def broad_role(text):
    # Inspect the user's words before a model can silently specialize them.
    first = re.split(r"\s+(?:in|at)\s+|,", text.strip(), maxsplit=1, flags=re.IGNORECASE)[0]
    role = re.sub(
        r"^(?:role\s*:\s*|(?:i want to hire|hiring|looking for)\s+(?:an?\s+)?)",
        "",
        first.strip().casefold(),
    ).strip()
    return role if role in ROLE_OPTIONS else None


def intake(s: State, *, provider: Provider) -> dict:
    text = s["text"]
    exchanges = s.get("exchanges", [])
    domain = broad_role(text)
    if domain:
        answer = next(
            (
                a.strip()
                for turn in reversed(exchanges)
                for q, a in zip(turn["questions"], turn["answers"])
                if "role" in q.casefold()
            ),
            "",
        )
        vague = {"", "anything", "any", "unsure", "idk", "i don't know", "not sure", "other"}
        if answer.casefold().strip(" .!?") in vague or broad_role(answer):
            question = (
                "Which specific role are you hiring for?"
                if not exchanges
                else "Which role best describes the work? Select a title or describe the main responsibility."
            )
            questions = [question]
            if not re.search(r"(?:,|\s+(?:in|at)\s+)\s*\S", text, re.IGNORECASE) or re.search(
                r"\btexas\s*$", text, re.IGNORECASE
            ):
                questions.append("Which city or region? You can also specify a statewide search.")
            return {"request": Request(questions=questions).model_dump()}
    req = provider.intake(text, exchanges)
    req.country = req.country.strip().lower()
    if domain and exchanges:
        # A selected title is authoritative even if the model guesses another.
        selected = next(
            (title for title in ROLE_OPTIONS[domain] if title.casefold() == answer.casefold()), None
        )
        if selected:
            req.role = selected
    if not req.questions and (not req.role or not req.location or not req.country):
        req.questions = ["Please specify the role, city and country."]
    return {"request": req.model_dump()}


def clarity(s: State):
    if s["request"]["questions"]:
        return "clarify" if len(s.get("exchanges", [])) < 2 else "unresolved"
    return "plan" if s["request"]["country"] in MARKETS else "unsupported"


def clarify(s: State):
    """Record answers after resume. LangGraph replays code above interrupt()."""
    questions = s["request"]["questions"]
    trace("clarification", questions=questions)
    payload = {"kind": "clarify", "questions": questions}
    domain = broad_role(s["text"])
    if domain and questions[0].startswith(("Which specific role", "Which role best")):
        payload["roles"] = ROLE_OPTIONS[domain]
    answers = interrupt(payload)
    return {"exchanges": [*s.get("exchanges", []), dict(questions=questions, answers=answers)]}


def plan(s: State, *, provider: Provider) -> dict:
    """Start with empty evidence even when reusing an approved date-range plan."""
    req = Request(**s["request"])
    if "plan" in s:
        draft = Plan(**s["plan"])
    else:
        draft = Plan(variants=provider.variants(req), location=req.location, country=req.country)
    return dict(
        plan=draft.model_dump(),
        history=[draft.model_dump()],
        attempt=0,
        jobs={},
        log=[],
        seen=[],
        stop=False,
    )


def review(s: State):
    response = interrupt({"kind": "review", "plan": s["plan"]})
    if response["action"] == "cancel":
        return {"status": "cancelled"}
    updated = Plan(**response["plan"]).model_dump()
    trace("plan.approved", plan=updated)
    return {"plan": updated, "history": [*s["history"], updated]}
