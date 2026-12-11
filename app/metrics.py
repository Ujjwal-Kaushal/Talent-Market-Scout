from collections import defaultdict
from datetime import UTC, datetime
from statistics import median, quantiles

from .models import Insight, MarketBrief
from .providers import CURRENCIES

ALIASES = {"postgres": "PostgreSQL", "postgresql": "PostgreSQL", "js": "JavaScript",
           "javascript": "JavaScript", "k8s": "Kubernetes", "kubernetes": "Kubernetes",
           "aws": "AWS", "amazon web services": "AWS", "sql": "SQL"}


def midpoint(job):
    factor = {"annual": 1, "monthly": 12, "hourly": 2080}.get(job["period"])
    low, high = job["low"], job["high"]
    if job["disclosed"] and low and high and high >= low and factor:
        return factor * (low+high)/2
    return None


def build_brief(s, demo):
    jobs, plan = s["jobs"], s["plan"]
    n = len(jobs)
    currency = CURRENCIES[plan["country"]]
    insights, warnings = [], []
    if n < plan["target"]:
        warnings.append(f"Only {n} of {plan['target']} target postings found.")
    if s["stop"]:
        warnings.append("Search stopped after partial retrieval due to a provider failure.")
    preferred = s["request"]["currency"] or s.get("preference")
    if preferred and preferred != currency:
        warnings.append(f"No FX conversion to {preferred}. Using local {currency}.")
    if demo:
        warnings.append("Synthetic example. No real vacancies or salary evidence.")

    def add(finding, ids, denominator=n):
        count = len(ids)
        coverage = denominator / n
        confidence = "Low"
        if count >= 30 and coverage >= .7 and not s["stop"] and n >= plan["target"]:
            confidence = "High"
        elif count >= 10 and coverage >= .4:
            confidence = "Medium"
        insights.append(Insight(finding=finding, ids=sorted(ids), support=count,
                                denominator=denominator, confidence=confidence))

    add(f"{n} unique matching ads over {plan['days']} days", jobs)
    week = [k for k, r in jobs.items() if r["age"] < 7]
    month = [k for k, r in jobs.items() if r["age"] < 30]
    add(f"{len(week)} posted in the last week", week)
    add(f"{len(month)} posted in the last 30 days", month)
    employers, skills = defaultdict(set), defaultdict(set)
    for key, job in jobs.items():
        if job["employer"]:
            employers[job["employer"].strip().casefold()].add(key)

    def top(groups):
        return sorted(groups, key=lambda k: (-len(groups[k]), k))[:5]

    for name in top(employers):
        add(f"{jobs[min(employers[name])]['employer']} advertised {len(employers[name])} roles", employers[name])
    paid = [k for k, r in jobs.items() if r["disclosed"] and (r["low"] or r["high"])]
    add(f"{len(paid)/n:.1%} disclosed pay", paid)
    pay = {k: midpoint(jobs[k]) for k in paid if midpoint(jobs[k]) is not None}
    band = None
    if pay:
        values = list(pay.values())
        q1, mid, q3 = (quantiles(values, n=4, method="inclusive") if len(values) > 1
                       else [median(values)]*3)
        add(f"Annual {currency} median {mid:,.0f} · middle 50% {q1:,.0f}–{q3:,.0f}", pay, len(pay))
        if len(values) >= 5:
            band = (q1, q3)
    if not band:
        warnings.append("Fewer than five comparable salaries. Salary band withheld.")
    analysed = set()
    for batch in s["batches"].values():
        for row in batch:
            if jobs[row["id"]]["description"]:
                analysed.add(row["id"])
                for skill in row["skills"]:
                    key = skill.casefold()
                    skills[ALIASES.get(key, key.capitalize())].add(row["id"])
    for name in top(skills):
        add(f"{name} mentioned in {len(skills[name])} ads", skills[name], len(analysed))
    if len(analysed) < n:
        warnings.append(f"Skill extraction covered {len(analysed)} of {n} ads.")

    firms = sum(bool(ids.intersection(month)) for ids in employers.values())
    label = "Competitive"
    limited = len(month) < 10 or s["stop"] or plan["days"] < 30 or n < plan["target"]
    if not limited and len(month) >= 40 and firms >= 15 and len(week)*2 >= len(month):
        label = "Hard to fill"
    elif (not limited and 10 <= len(month) < 20 and firms <= 5 and len(week)*4 < len(month)
          and sum(bool(jobs[k]["employer"]) for k in month) >= .8*len(month)):
        label = "Favourable"
    reason = f"{len(month)} ads from {firms} known employers in 30 days, {len(week)} in the last week."
    if limited:
        reason += " Provisional due to limited coverage."
    title = plan["variants"][0]
    summary = (f"{'Synthetic sample of' if demo else 'Found'} {n} matching ads for {title} "
               f"in {plan['location']}. {len(paid)} disclose pay and {len(pay)} provide comparable ranges.")
    return MarketBrief(
        summary=summary, insights=insights, hiring_outlook=dict(label=label, reason=reason),
        recommendations=dict(title=title, annual_band=band, skills=top(skills)),
        run_notes=dict(source="Synthetic demo" if demo else "The Adzuna API (https://www.adzuna.co.uk/)",
                       retrieved=datetime.now(UTC).isoformat(), request=s["text"], currency=currency,
                       exchanges=s.get("exchanges", []), plans=s["history"], attempts=s["log"],
                       relevant=n, analysed=len(analysed), retries=s["attempt"], warnings=warnings,
                       assumptions=["Demand is a proxy for competition. Candidate supply is unknown.",
                                    "Search results are a sample. Snippets may omit skills.",
                                    "Local annual pay midpoints only. Excludes predicted or unverified pay."]),
        evidence={k: {a: b for a, b in r.items() if a != "description"} for k, r in jobs.items()})


def markdown(brief):
    import json
    notes, rec, outlook = brief["run_notes"], brief["recommendations"], brief["hiring_outlook"]
    lines = ["# Talent Market Scout", "", brief["summary"], "", "## Insights", ""]
    for item in brief["insights"]:
        lines.append(f"- {item['finding']} ({item['confidence']}, {item['support']}/{item['denominator']})")
    band = rec["annual_band"]
    pay = f"{notes['currency']} {band[0]:,.0f}–{band[1]:,.0f}" if band else "Insufficient evidence"
    lines += ["", "## Recommendations", "", f"- Title — {rec['title']}", f"- Annual pay — {pay}",
              "- Skills — " + (", ".join(rec["skills"]) or "Insufficient evidence"),
              "", "## Hiring outlook", "", outlook["label"] + " — " + outlook["reason"],
              "", "## Run notes", "", notes["source"], "", *notes["warnings"], *notes["assumptions"],
              "", "See the companion JSON for posting IDs and supporting records.", "",
              "<details><summary>Search and clarification history</summary>", "",
              "    " + json.dumps(notes, ensure_ascii=False), "", "</details>"]
    return "\n".join(lines) + "\n"
