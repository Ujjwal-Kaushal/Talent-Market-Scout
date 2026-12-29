"""Search rounds and retry policy. Network retries belong to the Adzuna client."""

from ..adzuna import PageUnavailable, jobs_tool
from ..models import MAX_SEARCH_RETRIES, Plan, State
from ..providers import ModelFailure, Provider
from ..trace import trace
from .postings import MAX_PAGES_PER_ROUND, clean, next_sample


def retry_payload(source):
    """Continue a partial search in a fresh thread, retaining only search inputs and evidence."""
    if (
        not source.get("result")
        or not source.get("log")
        or len(source["jobs"]) >= source["plan"]["target"]
        or source["attempt"] >= MAX_SEARCH_RETRIES
    ):
        raise ValueError("No further search retries are available for this report.")
    fields = (
        "text",
        "request",
        "review",
        "preference",
        "exchanges",
        "plan",
        "history",
        "attempt",
        "jobs",
        "seen",
        "log",
    )
    return {key: source[key] for key in fields if key in source} | {"stop": False}


def choose(s: State, *, provider: Provider) -> dict:
    try:
        calls = provider.choose(Plan(**s["plan"]), s["log"], s["attempt"])
    except ModelFailure as exc:
        message = str(exc)
    except Exception as exc:
        trace("search.planning_error", error=type(exc).__name__)
        message = "Could not prepare the job search. Check the server trace or try again."
    else:
        if calls:
            trace("search.calls", attempt=s["attempt"], plan=s["plan"], calls=calls)
            return {"calls": calls}
        message = "No additional search calls were available."
    # Do not report a proposed expansion that never reached the jobs tool.
    update = {"calls": [], "stop": True, "message": message}
    trace("search.stopped", reason=message, matches=len(s["jobs"]))
    if s["attempt"]:
        update.update(plan=s["history"][-2], history=s["history"][:-1], attempt=s["attempt"] - 1)
    return update


def fetch(s: State, *, provider: Provider) -> dict:
    """Collect one bounded round. Keep successful pages if a later page times out."""
    plan = Plan(**s["plan"])
    jobs, seen, log = s["jobs"].copy(), set(s["seen"]), s["log"].copy()
    pending = list(s["calls"])
    page_ids = set()
    for _ in range(MAX_PAGES_PER_ROUND):
        extra = None if provider.demo else next_sample(plan, log, jobs, s["attempt"])
        # Sample older results early, then finish the planned pages before
        # requesting extra pages to make up for filtering and duplicates.
        if extra and (
            not pending
            or len(jobs) >= plan.target
            or (extra["order"] == "relevance" and extra["page"] == 1)
        ):
            call = extra
        elif pending and len(jobs) < plan.target:
            call = pending.pop(0)
        else:
            break
        order = call.get("order", "date")
        tool = jobs_tool(
            provider.settings, plan, order=order, telemetry=provider.telemetry
        )
        event = dict(call, order=order, days=plan.days, attempt=s["attempt"], added=0)
        log.append(event)
        trace(
            "tool.invoke",
            tool=tool.name,
            query=call["query"],
            page=call["page"],
            order=order,
            source="adaptive" if call is extra else "planned",
        )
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
                    keys.add(
                        str(
                            [job[k] for k in ("title", "employer", "location", "description")]
                        ).casefold()
                    )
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


def enough(s: State):
    """Only a completed round with a shortfall can trigger another expansion."""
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
    trace(
        "graph.decision",
        matches=count,
        target=target,
        retries_used=s["attempt"],
        next_node=route,
        reason=reason,
    )
    return route


def broaden(s: State):
    """Preserve accumulated ads and the approved maximum date range policy."""
    p = Plan(**s["plan"])
    # Older generated plans sometimes included distinct occupations as synonyms.
    # Keep retries for Data Scientist within the approved discipline.
    if p.variants == s["history"][0]["variants"] and p.variants[0].casefold() == "data scientist":
        other_roles = {
            "data analyst",
            "machine learning engineer",
            "data modeler",
            "research scientist",
        }
        p.variants = [title for title in p.variants if title.casefold() not in other_roles]
    # Broaden titles first. With only one approved title, widen dates sooner.
    if p.expand_dates and (s["attempt"] == 1 or len(p.variants) == 1):
        p.days = min(90, p.days * 2)
    trace(
        "search.broaden",
        retry=s["attempt"] + 1,
        previous_days=s["plan"]["days"],
        days=p.days,
        eligible_titles=p.variants,
    )
    return dict(
        attempt=s["attempt"] + 1, plan=p.model_dump(), history=[*s["history"], p.model_dump()]
    )
