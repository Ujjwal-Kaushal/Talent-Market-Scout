import math
import re
from datetime import UTC, datetime

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from .metrics import build_brief
from .models import Plan, Request, State
from .providers import CURRENCIES, jobs_tool


def clean(row, plan, constraints):
    """Strict title screen. Adzuna applies the plan's location filter."""
    title = row["title"].strip()
    words = lambda s: set(re.findall(r"[\w+#]+", s.casefold().replace("sr.", "senior")))
    if not any(words(q) <= words(title) for q in plan.variants):
        return None
    description = str(row.get("description") or "")[:2000]
    if "remote" in constraints.lower() and "remote" not in (title + description).lower():
        return None
    date = datetime.fromisoformat(row["created"].replace("Z", "+00:00"))
    age = (datetime.now(UTC) - date).days
    if not 0 <= age < plan.days or not row["id"]:
        return None

    def amount(key):
        try:
            value = float(row.get(key))
            if math.isfinite(value) and value > 0:
                return value
        except (TypeError, ValueError):
            pass
        return None

    return dict(id=str(row["id"]), title=title, description=description,
                location=(row.get("location") or {}).get("display_name", ""),
                employer=(row.get("company") or {}).get("display_name", ""),
                posted=date.date().isoformat(), age=age, url=row.get("redirect_url", ""),
                low=amount("salary_min"), high=amount("salary_max"),
                disclosed=row.get("salary_is_predicted") in (0, "0", False),
                period=row.get("period", "annual"), currency=CURRENCIES[plan.country])


def dispatch(state):
    if not state["jobs"]:
        return "empty"
    rows = list(state["jobs"].values())
    return [Send("analyse", {"key": str(i), "rows": rows[i:i+25]})
            for i in range(0, len(rows), 25)]


def build_graph(provider, saver, store):
    graph = StateGraph(State)

    def intake(s):
        req = provider.intake(s["text"], s.get("exchanges", []))
        if not req.questions and (not req.role or not req.location or not req.country):
            req.questions = ["Please specify the role, city and country."]
        return {"request": req.model_dump()}

    def clarity(s):
        if s["request"]["questions"]:
            return "clarify" if len(s.get("exchanges", [])) < 2 else "unresolved"
        return "plan" if s["request"]["country"] in CURRENCIES else "unsupported"

    def clarify(s):
        questions = s["request"]["questions"]
        answers = interrupt({"kind": "clarify", "questions": questions})
        return {"exchanges": [*s.get("exchanges", []), dict(questions=questions, answers=answers)]}

    def plan(s):
        req = Request(**s["request"])
        draft = Plan(variants=provider.variants(req), location=req.location, country=req.country)
        return dict(plan=draft.model_dump(), history=[draft.model_dump()], attempt=0,
                    jobs={}, log=[], seen=[], stop=False)

    def review(s):
        response = interrupt({"kind": "review", "plan": s["plan"]})
        if response["action"] == "cancel":
            return {"status": "cancelled"}
        updated = Plan(**response["plan"]).model_dump()
        return {"plan": updated, "history": [*s["history"], updated]}

    def choose(s):
        try:
            calls = provider.choose(Plan(**s["plan"]), s["log"], s["attempt"])
        except Exception:
            return {"calls": [], "stop": True}
        return {"calls": calls}

    def fetch(s):
        plan = Plan(**s["plan"])
        tool = jobs_tool(provider.settings, plan)
        jobs, seen, log = s["jobs"].copy(), set(s["seen"]), s["log"].copy()
        for call in s["calls"]:
            event = dict(**call, days=plan.days, attempt=s["attempt"], added=0)
            log.append(event)
            try:
                rows = tool.invoke(call)
            except Exception:
                event["failed"] = True
                return dict(jobs=jobs, log=log, seen=sorted(seen), stop=True)
            event["fetched"] = len(rows)
            for raw in rows:
                try:
                    job = clean(raw, plan, s["request"]["constraints"])
                    if not job:
                        continue
                    keys = {"id:" + job["id"]}
                    if job["url"]:
                        keys.add("url:" + job["url"].split("?")[0])
                    if job["employer"] and job["description"] and not provider.demo:
                        keys.add(str([job[k] for k in ("title", "employer", "location", "description")]).casefold())
                    if seen & keys:
                        continue
                    seen.update(keys)
                    jobs[job["id"]] = job
                    event["added"] += 1
                except (TypeError, KeyError, ValueError, AttributeError):
                    continue
            if len(jobs) >= plan.target:
                break
        return dict(jobs=jobs, log=log, seen=sorted(seen))

    def enough(s):
        if len(s["jobs"]) < s["plan"]["target"] and s["attempt"] < 2 and not s["stop"]:
            return "broaden"
        return "split"

    def broaden(s):
        p = Plan(**s["plan"])
        if s["attempt"] == 1 and p.expand_dates:
            p.days = min(90, p.days * 2)
        return dict(attempt=s["attempt"]+1, plan=p.model_dump(),
                    history=[*s["history"], p.model_dump()])

    def analyse(batch):
        rows = batch["rows"]
        try:
            output = provider.analyse(rows)
        except Exception:
            output = []
        valid = {row["id"]: row for row in rows}
        accepted = {}
        for item in output:
            key = item["id"]
            if key in valid and key not in accepted:
                text = valid[key]["description"].casefold()
                accepted[key] = dict(id=key, skills=[skill.strip() for skill in item["skills"]
                                     if skill.strip() and skill.casefold() in text])
        return {"batches": {batch["key"]: list(accepted.values())}}

    def report(s):
        brief = build_brief(s, provider.demo)
        return {"result": brief.model_dump(mode="json"), "status": "completed"}

    def empty(s):
        return dict(status="unavailable" if s["stop"] else "insufficient",
                    message="Jobs API failed. Check credentials or retry later." if s["stop"]
                    else "No matching ads. Try a broader title or location.")

    for node in (intake, clarify, plan, review, choose, fetch, broaden, analyse, report, empty):
        graph.add_node(node)
    graph.add_node("split", lambda s: {})
    graph.add_node("unresolved", lambda s: dict(status="insufficient", message="Please start again with a specific role and location."))
    graph.add_node("unsupported", lambda s: dict(status="insufficient", message="This country is currently unsupported."))
    graph.add_edge(START, "intake")
    graph.add_conditional_edges("intake", clarity, ["clarify", "plan", "unresolved", "unsupported"])
    graph.add_edge("clarify", "intake")
    graph.add_conditional_edges("plan", lambda s: "review" if s["review"] else "choose", ["review", "choose"])
    graph.add_conditional_edges("review", lambda s: END if s.get("status") == "cancelled" else "choose", [END, "choose"])
    graph.add_conditional_edges("choose", lambda s: "fetch" if s["calls"] else "split", ["fetch", "split"])
    graph.add_conditional_edges("fetch", enough, ["broaden", "split"])
    graph.add_edge("broaden", "choose")
    graph.add_conditional_edges("split", dispatch, ["analyse", "empty"])
    graph.add_edge("analyse", "report")
    for name in ("report", "empty", "unresolved", "unsupported"):
        graph.add_edge(name, END)
    return graph.compile(checkpointer=saver, store=store)
