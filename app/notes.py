"""Provenance, search history and limitations shared by all report types."""

from collections import defaultdict
from datetime import UTC, datetime

from .markets import CURRENCIES
from .models import MAX_SEARCH_RETRIES, NoEvidence, RunNotes, SearchRound


def search_rounds(events):
    """One expansion can fetch several pages. Count only rounds that reached the tool."""
    groups = defaultdict(list)
    for event in events:
        groups[event["attempt"]].append(event)
    total, rounds = 0, []
    for attempt, calls in sorted(groups.items()):
        added = sum(call["added"] for call in calls)
        total += added
        rounds.append(
            SearchRound(
                attempt=attempt,
                queries=list(dict.fromkeys(call["query"] for call in calls)),
                days=calls[0]["days"],
                fetched=sum(call.get("fetched", 0) for call in calls),
                added=added,
                total=total,
                failed=any(call.get("failed") for call in calls),
            )
        )
    return rounds


def run_notes(s, demo, analysed=0, skill_matches=0, keyword_only=0, warnings=()):
    plan, jobs = s["plan"], s["jobs"]
    target, n = plan["target"], len(jobs)
    currency = CURRENCIES[plan["country"]]
    rounds = search_rounds(s["log"])
    retries = sum(r.attempt > 0 for r in rounds)
    if s["stop"] and retries < MAX_SEARCH_RETRIES:
        reason = "A provider error interrupted the search. Only retrieved postings were analysed."
    elif n >= target:
        reason = "The search reached its target."
    elif retries == MAX_SEARCH_RETRIES:
        reason = f"Both retries used. Found {n} of {target} requested postings."
    else:
        reason = "No further approved searches were available."
    warnings = list(warnings)
    dates = sorted({job["posted"] for job in jobs.values()})
    coverage = ""
    if dates:
        span = dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}"
        coverage = (
            f"Posting dates in this sample: {span} "
            f"({len(dates)} distinct {'date' if len(dates) == 1 else 'dates'} "
            f"in a {plan['days']}-day search)."
        )
        if len(dates) == 1 and plan["days"] > 1:
            warnings.append(
                "All retained ads have one posting date. Other days may have vacancies."
            )
    if any(e.get("order") == "relevance" for e in s["log"]):
        coverage += " Sampled by date and relevance. Counts do not cover every vacancy."
    ahead = sum(bool(job.get("timestamp_ahead")) for job in jobs.values())
    if ahead:
        warnings.append(
            f"{ahead} of {n} ads had timestamps up to six hours ahead of retrieval. "
            "They count as less than a day old. Exact posting times are uncertain."
        )
    if n < target:
        warnings.insert(0, f"Only {n} of {target} target postings found.")
    if s["stop"]:
        warnings.append(s.get("message", "Search stopped early due to a provider failure."))
    for event in s["log"]:
        if event.get("failed"):
            detail = event.get("error", "provider error")
            warnings.append(
                f"{event['query']} page {event['page']} could not be retrieved ({detail})."
            )
    preferred = (s["request"]["currency"] or s.get("preference") or "").upper()
    if preferred and preferred != currency:
        warnings.append(f"No FX conversion to {preferred}. Using local {currency}.")
    if demo:
        warnings.append("Synthetic example. No real vacancies or salary evidence.")
    assumptions = [
        "Counts cover unique matching ads in the search sample. Job snippets may omit skills.",
        "Hiring competition is estimated from demand. Candidate supply is unknown.",
        f"Pay is compared in {currency} per year using range midpoints. Predicted and unverified pay are excluded.",
        "The recommended band uses the middle 50% of at least five comparable postings.",
    ]
    periods = {row["period"] for row in jobs.values()}
    if "hourly" in periods:
        assumptions.append("Hourly rates assume 40 hours per week for 52 weeks.")
    if "monthly" in periods:
        assumptions.append("Monthly amounts are multiplied by 12.")
    review = "No approval requested."
    if s.get("review") and len(s["history"]) >= 2:
        draft, approved = s["history"][:2]
        edits = [key.replace("_", " ") for key in draft if approved[key] != draft[key]]
        review = (
            "Approved without changes."
            if not edits
            else "Approved after editing " + ", ".join(edits) + "."
        )
    return RunNotes(
        date_coverage=coverage.strip(),
        source="Synthetic demo" if demo else "The Adzuna API (https://www.adzuna.co.uk/)",
        retrieved=datetime.now(UTC).isoformat(),
        request=s["text"],
        currency=currency,
        exchanges=s.get("exchanges", []),
        plan_review=review,
        plans=s["history"],
        attempts=s["log"],
        rounds=rounds,
        target=target,
        relevant=n,
        analysed=analysed,
        skill_matches=skill_matches,
        keyword_only=keyword_only,
        retries=retries,
        stop_reason=reason,
        warnings=warnings,
        assumptions=assumptions,
    )


def build_empty(s, demo):
    plan = s["plan"]
    fetched = sum(event.get("fetched", 0) for event in s["log"])
    return NoEvidence(
        summary=f"No matching ads retained for {plan['variants'][0]} in {plan['location']}. "
        f"The search fetched {fetched} records across all attempts. "
        "This sample cannot establish whether vacancies exist.",
        run_notes=run_notes(s, demo),
    )
