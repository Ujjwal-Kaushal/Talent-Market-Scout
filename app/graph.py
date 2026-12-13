import math
import re
from datetime import UTC, datetime, timedelta

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from .metrics import build_brief, build_empty
from .skills import mentions
from .trace import trace
from .models import MAX_SEARCH_RETRIES, Plan, Request, State
from .providers import CURRENCIES, MARKETS, ModelFailure, PageUnavailable, jobs_tool


def retry_payload(source):
    """Continue a partial search in a fresh thread, retaining only search inputs and evidence."""
    if (not source.get("result") or not source.get("log")
            or len(source["jobs"]) >= source["plan"]["target"]
            or source["attempt"] >= MAX_SEARCH_RETRIES):
        raise ValueError("No further search retries are available for this report.")
    fields = ("text", "request", "review", "preference", "exchanges", "plan", "history",
              "attempt", "jobs", "seen", "log")
    return {key: source[key] for key in fields if key in source} | {"stop": False}


def clean(row, plan, constraints):
    """Strict title screen. Adzuna applies the plan's location filter."""
    title = row["title"].strip()
    words = lambda s: set(re.findall(r"[\w+#]+", s.casefold().replace("sr.", "senior")))
    def title_matches(query):
        if query.casefold() == "data analyst":
            return re.search(r"\bdata[\s-]+analyst\b", title, re.I)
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

    return dict(id=str(row["id"]), title=title, description=description,
                location=(row.get("location") or {}).get("display_name", ""),
                employer=(row.get("company") or {}).get("display_name", ""),
                posted=date.date().isoformat(), age=age, url=row.get("redirect_url", ""),
                source_created=row["created"], timestamp_ahead=ahead,
                low=amount("salary_min"), high=amount("salary_max"),
                disclosed=row.get("salary_is_predicted") in (0, "0", False),
                period=row.get("period", "annual"), currency=CURRENCIES[plan.country])


MAX_PAGES_PER_ROUND = 6


def next_sample(plan, log, jobs, attempt):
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
    titles = list(dict.fromkeys(e["query"] for e in current if e.get("fetched") == 25))
    for order in (["relevance", "date"] if narrow else ["date", "relevance"]):
        for title in titles:
            pages = [e for e in window if e["query"] == title and e.get("order", "date") == order]
            if any(e.get("failed") or e.get("fetched", 0) < 25 or e.get("repeated") for e in pages):
                continue
            if not short and (order == "date" or len(pages) >= 2):
                continue
            used = {e["page"] for e in pages}
            for page in range(1, 11):
                if page not in used:
                    return dict(query=title, page=page, order=order)
    return None


def dispatch(state):
    if not state["jobs"]:
        return "empty"
    rows = list(state["jobs"].values())
    return [Send("analyse", {"key": str(i), "rows": rows[i:i+25]})
            for i in range(0, len(rows), 25)]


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
    first = re.split(r"\s+(?:in|at)\s+|,", text.strip(), maxsplit=1, flags=re.I)[0]
    role = re.sub(r"^(?:role\s*:\s*|(?:i want to hire|hiring|looking for)\s+(?:an?\s+)?)",
                  "", first.strip().casefold()).strip()
    return role if role in ROLE_OPTIONS else None


def build_graph(provider, saver, store):
    graph = StateGraph(State)

    def intake(s):
        text = s["text"]
        exchanges = s.get("exchanges", [])
        domain = broad_role(text)
        if domain:
            answer = next((a.strip() for turn in reversed(exchanges)
                           for q, a in zip(turn["questions"], turn["answers"])
                           if "role" in q.casefold()), "")
            vague = {"", "anything", "any", "unsure", "idk", "i don't know", "not sure", "other"}
            if answer.casefold().strip(" .!?") in vague or broad_role(answer):
                question = ("Which specific role are you hiring for?" if not exchanges else
                            "Which role best describes the work? Select a title or describe the main responsibility.")
                questions = [question]
                if not re.search(r"(?:,|\s+(?:in|at)\s+)\s*\S", text, re.I) or re.search(r"\btexas\s*$", text, re.I):
                    questions.append("Which city or region? You can also specify a statewide search.")
                return {"request": Request(questions=questions).model_dump()}
        req = provider.intake(text, exchanges)
        req.country = req.country.strip().lower()
        if domain and exchanges:
            # A selected title is authoritative even if the model guesses another.
            selected = next((title for title in ROLE_OPTIONS[domain]
                             if title.casefold() == answer.casefold()), None)
            if selected:
                req.role = selected
        if not req.questions and (not req.role or not req.location or not req.country):
            req.questions = ["Please specify the role, city and country."]
        return {"request": req.model_dump()}

    def clarity(s):
        if s["request"]["questions"]:
            return "clarify" if len(s.get("exchanges", [])) < 2 else "unresolved"
        return "plan" if s["request"]["country"] in MARKETS else "unsupported"

    def clarify(s):
        questions = s["request"]["questions"]
        trace("clarification", questions=questions)
        payload = {"kind": "clarify", "questions": questions}
        domain = broad_role(s["text"])
        if domain and questions[0].startswith(("Which specific role", "Which role best")):
            payload["roles"] = ROLE_OPTIONS[domain]
        answers = interrupt(payload)
        return {"exchanges": [*s.get("exchanges", []), dict(questions=questions, answers=answers)]}

    def plan(s):
        req = Request(**s["request"])
        if "plan" in s:
            draft = Plan(**s["plan"])
        else:
            draft = Plan(variants=provider.variants(req), location=req.location, country=req.country)
        return dict(plan=draft.model_dump(), history=[draft.model_dump()], attempt=0,
                    jobs={}, log=[], seen=[], stop=False)

    def review(s):
        response = interrupt({"kind": "review", "plan": s["plan"]})
        if response["action"] == "cancel":
            return {"status": "cancelled"}
        updated = Plan(**response["plan"]).model_dump()
        trace("plan.approved", plan=updated)
        return {"plan": updated, "history": [*s["history"], updated]}

    def choose(s):
        try:
            calls = provider.choose(Plan(**s["plan"]), s["log"], s["attempt"])
        except ModelFailure as exc:
            message = str(exc)
        except Exception:
            message = "Search planning failed. Check provider settings or retry later."
        else:
            if calls:
                trace("search.calls", attempt=s["attempt"], plan=s["plan"], calls=calls)
                return {"calls": calls}
            message = "No additional search calls were available."
        # Do not report a proposed expansion that never reached the jobs tool.
        update = {"calls": [], "stop": True, "message": message}
        trace("search.stopped", reason=message, matches=len(s["jobs"]))
        if s["attempt"]:
            update.update(plan=s["history"][-2], history=s["history"][:-1], attempt=s["attempt"]-1)
        return update

    def fetch(s):
        plan = Plan(**s["plan"])
        jobs, seen, log = s["jobs"].copy(), set(s["seen"]), s["log"].copy()
        pending = list(s["calls"])
        page_ids = set()
        for _ in range(MAX_PAGES_PER_ROUND):
            extra = None if provider.demo else next_sample(plan, log, jobs, s["attempt"])
            # Sample older results early, then finish the planned pages before
            # requesting extra pages to make up for filtering and duplicates.
            if extra and (not pending or len(jobs) >= plan.target or
                          (extra["order"] == "relevance" and extra["page"] == 1)):
                call = extra
            elif pending and len(jobs) < plan.target:
                call = pending.pop(0)
            else:
                break
            order = call.get("order", "date")
            tool = jobs_tool(provider.settings, plan, order=order)
            event = dict(call, order=order, days=plan.days, attempt=s["attempt"], added=0)
            log.append(event)
            try:
                rows = tool.invoke({"query": call["query"], "page": call["page"]})
            except PageUnavailable as exc:
                event.update(failed=True, error=str(exc))
                trace("search.page_failed", **event)
                # Skip the affected page. Never broaden on a total outage.
                continue
            except Exception:
                event["failed"] = True
                trace("search.page_failed", **event)
                return dict(jobs=jobs, log=log, seen=sorted(seen), stop=True)
            event["fetched"] = len(rows)
            ids = frozenset(str(r["id"]) for r in rows if isinstance(r, dict) and r.get("id"))
            if ids and ids in page_ids:
                event["repeated"] = True
                trace("search.page", **event, total=len(jobs))
                continue
            page_ids.add(ids)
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
            trace("search.page", **event, total=len(jobs))
        outage = all(e.get("failed") for e in log if e["attempt"] == s["attempt"])
        return dict(jobs=jobs, log=log, seen=sorted(seen), stop=outage)

    def enough(s):
        count, target = len(s["jobs"]), s["plan"]["target"]
        route = "split"
        if count >= target:
            reason = "Target reached"
        elif s["stop"]:
            reason = "Provider interrupted search"
        elif s["attempt"] >= MAX_SEARCH_RETRIES:
            reason = "Retry limit reached"
        else:
            route = "broaden"
            reason = "Below target after filtering and deduplication"
        trace("graph.decision", matches=count, target=target, retries_used=s["attempt"],
              next_node=route, reason=reason)
        return route

    def broaden(s):
        p = Plan(**s["plan"])
        # Older generated plans sometimes included distinct occupations as synonyms.
        # Keep retries for Data Scientist within the approved discipline.
        if p.variants == s["history"][0]["variants"] and p.variants[0].casefold() == "data scientist":
            other_roles = {"data analyst", "machine learning engineer", "data modeler", "research scientist"}
            p.variants = [title for title in p.variants if title.casefold() not in other_roles]
        # Broaden titles first. With only one approved title, widen dates sooner.
        if p.expand_dates and (s["attempt"] == 1 or len(p.variants) == 1):
            p.days = min(90, p.days * 2)
        trace("search.broaden", retry=s["attempt"]+1, previous_days=s["plan"]["days"],
              days=p.days, eligible_titles=p.variants)
        return dict(attempt=s["attempt"]+1, plan=p.model_dump(),
                    history=[*s["history"], p.model_dump()])

    def analyse(batch):
        rows = batch["rows"]
        try:
            output = provider.analyse(rows)
        except Exception as exc:
            trace("analysis.keyword_fallback", batch=batch["key"], error=type(exc).__name__)
            output = []
        suggestions = {item["id"]: item for item in output}
        accepted = []
        for job in rows:
            key = job["id"]
            observation = suggestions.get(key, {})
            requested = observation.get("requested_skills", [])
            evidence = mentions(job, [*observation.get("skills", []), *requested])
            demand = mentions(job, requested, suggested_only=True)
            accepted.append(dict(id=key, skills=list(evidence), mentions=evidence,
                                 requested=demand,
                                 fallback=key not in suggestions))
        return {"batches": {batch["key"]: accepted}}

    def report(s):
        brief = build_brief(s, provider.demo)
        return {"result": brief.model_dump(mode="json"), "status": "completed"}

    def empty(s):
        if s["stop"]:
            return dict(status="unavailable", message=s.get("message", "Search failed. Check provider settings or retry later."))
        report = build_empty(s, provider.demo)
        return dict(status="insufficient", message=report.summary, result=report.model_dump(mode="json"))

    for node in (intake, clarify, plan, review, choose, fetch, broaden, analyse, report, empty):
        graph.add_node(node)
    graph.add_node("split", lambda s: {})
    graph.add_node("unresolved", lambda s: dict(status="insufficient", message="Please start again with a specific role and location."))
    graph.add_node("unsupported", lambda s: dict(status="insufficient", message=
        "This country is outside our Adzuna search coverage. Supported countries include "
        + ", ".join(sorted(name for name, _ in MARKETS.values())) + "."))
    def start(s):
        if s.get("log"):
            return "broaden"
        return "plan" if "plan" in s else "intake"

    graph.add_conditional_edges(START, start, ["plan", "intake", "broaden"])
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
