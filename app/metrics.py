"""Deterministic market statistics. Every insight retains its supporting ad IDs."""

from collections import defaultdict
from dataclasses import dataclass
from statistics import median, quantiles

from .models import Insight, MarketBrief
from .notes import run_notes


def midpoint(job):
    factor = {"annual": 1, "monthly": 12, "hourly": 2080}.get(job["period"])
    low, high = job["low"], job["high"]
    if job["disclosed"] and low and high and high >= low and factor:
        return factor * (low + high) / 2
    return None


def build_brief(s, demo: bool) -> MarketBrief:
    """Compute all findings against the same deduplicated sample and confidence policy."""
    jobs, plan = s["jobs"], s["plan"]
    n = len(jobs)
    insights, warnings = [], []

    groups = defaultdict(list)
    for key, job in jobs.items():
        if job["employer"] and job["description"]:
            groups[job["employer"].casefold(), job["description"].casefold()].append(key)
    repeated = max(groups.values(), key=len, default=[])
    concentrated = len(repeated) >= 5 and len(repeated) * 2 >= n
    if concentrated:
        company = jobs[repeated[0]]["employer"]
        locations = len({jobs[k]["location"] for k in repeated})
        warnings.append(
            f"{company} accounts for {len(repeated)} of {n} ads with identical text across "
            f"{locations} location labels. These may represent one campaign. "
            "Ad counts do not establish the number of distinct vacancies."
        )

    single_date = plan["days"] > 1 and len({j["posted"] for j in jobs.values()}) == 1

    def confidence_for(ids, denominator):
        count = len(ids)
        coverage = denominator / n
        confidence = "Low"
        if (
            count >= 30
            and coverage >= 0.7
            and not s["stop"]
            and n >= plan["target"]
            and not concentrated
            and not single_date
        ):
            confidence = "High"
        elif count >= 10 and coverage >= 0.4:
            confidence = "Medium"
        return confidence

    def add(finding, ids, denominator=n, category="Demand"):
        insights.append(
            Insight(
                category=category,
                finding=finding,
                ids=sorted(ids),
                support=len(ids),
                denominator=denominator,
                confidence=confidence_for(ids, denominator),
            )
        )

    add(f"{n} matching ad records over {plan['days']} days", jobs)
    week = [k for k, r in jobs.items() if r["age"] < 7]
    month = [k for k, r in jobs.items() if r["age"] < 30]
    if plan["days"] >= 7:
        add(f"{len(week)} posted in the last week", week)
    if plan["days"] >= 30:
        add(f"{len(month)} posted in the last 30 days", month)
    employers = defaultdict(set)
    for key, job in jobs.items():
        if job["employer"]:
            employers[job["employer"].strip().casefold()].add(key)

    for name in ranked(employers)[:5]:
        add(
            f"{jobs[min(employers[name])]['employer']} posted {len(employers[name])} ads",
            employers[name],
            category="Employers",
        )
    disclosed, usable, band, compensation = compensation_stats(jobs, groups, add, warnings)
    skill_stats = collect_skills(s, confidence_for, add, warnings)
    demand = [row["name"] for row in skill_stats.requested]
    outlook = hiring_outlook(
        s, employers, week, month, single_date, company if concentrated else None
    )
    title = plan["variants"][0]
    notes = run_notes(
        s, demo, skill_stats.analysed, len(skill_stats.mentions), skill_stats.fallback, warnings
    )
    summary = (
        f"{'Synthetic sample of' if demo else 'Found'} {n} matching ads for {title} "
        f"in {plan['location']} over {plan['days']} days. "
        f"{disclosed} disclose pay and {usable} have usable pay figures."
    )
    if n < plan["target"]:
        summary += f" The sample fell short of the {plan['target']}-posting target."
    elif concentrated:
        summary += f" Repeated ads from {company} may skew the results."
    elif demand:
        summary += f" {demand[0]} was among the most requested skills."
    return MarketBrief(
        requested_skills=skill_stats.requested,
        summary=summary,
        insights=insights,
        compensation=compensation,
        hiring_outlook=outlook,
        recommendations=dict(title=title, annual_band=band, skills=demand[:5]),
        run_notes=notes,
        evidence={
            k: {a: b for a, b in r.items() if a != "description"}
            | {
                "skill_mentions": skill_stats.mentions.get(k, {}),
                "requested_skills": skill_stats.requests.get(k, {}),
            }
            for k, r in jobs.items()
        },
    )


def compensation_stats(jobs, groups, add, warnings):
    """Separate advertised pay from comparable pay and withhold skewed recommendations."""
    n = len(jobs)
    paid = [k for k, r in jobs.items() if r["disclosed"] and (r["low"] or r["high"])]
    add(f"{len(paid) / n:.1%} disclosed pay", paid, category="Compensation")
    pay = {k: midpoint(jobs[k]) for k in paid if midpoint(jobs[k]) is not None}
    band = None
    compensation = None
    if pay:
        values = list(pay.values())
        q1, mid, q3 = (
            quantiles(values, n=4, method="inclusive") if len(values) > 1 else [median(values)] * 3
        )
        add(f"{len(pay)} ads supplied usable pay figures", pay, category="Compensation")
        same = max(
            ([k for k in group if k in pay] for group in groups.values()), key=len, default=[]
        )
        caveat = ""
        if len(same) >= 5 and len(same) * 2 >= len(pay):
            caveat = (
                f"{jobs[same[0]]['employer']} supplied {len(same)} of {len(pay)} pay figures "
                "from ads with identical text. Treat this distribution as descriptive only."
            )
            warnings.append(caveat)
        compensation = dict(count=len(pay), p25=q1, median=mid, p75=q3, caveat=caveat)
        if len(values) >= 5 and not caveat:
            band = (q1, q3)
    if len(pay) < 5:
        warnings.append("Fewer than five comparable salaries. Salary band withheld.")
    return len(paid), len(pay), band, compensation


def hiring_outlook(s, employers, week, month, single_date, company):
    """Estimate competition from recent demand. These ads cannot measure candidate supply."""
    jobs, plan = s["jobs"], s["plan"]
    n = len(jobs)
    firms = sum(bool(ids.intersection(month)) for ids in employers.values())
    label = "Competitive"
    limited = single_date or len(month) < 10 or s["stop"] or plan["days"] < 30 or n < plan["target"]
    if not limited and len(month) >= 40 and firms >= 15 and len(week) * 2 >= len(month):
        label = "Hard to fill"
    elif (
        not limited
        and 10 <= len(month) < 20
        and firms <= 5
        and len(week) * 4 < len(month)
        and sum(bool(jobs[k]["employer"]) for k in month) >= 0.8 * len(month)
    ):
        label = "Favourable"
    reason = (
        f"{len(month)} ads from {firms} known employers over {min(30, plan['days'])} days, "
        f"{len(week)} in the last {min(7, plan['days'])} days."
    )
    if limited:
        reason += " Provisional due to limited coverage."
    explanation = {
        "Hard to fill": "At least 40 ads in 30 days, 15 or more employers and at least half the ads posted in the last week suggest strong competition.",
        "Competitive": "The sample is too limited for a firm assessment."
        if limited
        else "Hiring activity falls between the low and high competition thresholds.",
        "Favourable": "Fewer than 20 recent ads, at most five employers and low weekly activity suggest limited hiring competition.",
    }[label]
    explanation += " This is a sample of advertisements. Candidate availability was not measured."
    if company:
        explanation += f" Repeated ads from {company} may overstate demand."
    return dict(label=label, reason=reason, explanation=explanation)


def ranked(groups):
    return sorted(groups, key=lambda k: (-len(groups[k]), k.casefold()))


@dataclass
class SkillStats:
    """Keep all verified mentions separate from explicit requirements."""

    analysed: int
    fallback: int
    requested: list[dict]
    mentions: dict
    requests: dict


def collect_skills(s, confidence_for, add, warnings) -> SkillStats:
    """Aggregate by posting ID so repeated phrases cannot inflate the rankings."""
    jobs = s["jobs"]
    n = len(jobs)
    skills = defaultdict(set)
    analysed, fallback = set(), set()
    skill_evidence = {}
    requested, request_evidence = defaultdict(set), {}
    for batch in s["batches"].values():
        for row in batch:
            key = row["id"]
            if jobs[key]["description"] or jobs[key]["title"]:
                analysed.add(key)
                if row.get("fallback"):
                    fallback.add(key)
                for skill in row["skills"]:
                    if skill.casefold() in {
                        "instant pay",
                        "instant payout",
                        "sign-on bonus",
                        "daily pay",
                    }:
                        continue
                    label = {"cdl-a": "CDL-A", "otr": "OTR"}.get(skill.casefold(), skill)
                    skills[label].add(key)
                    skill_evidence.setdefault(key, {})[label] = row["mentions"].get(skill, skill)
                    if skill in row.get("requested", {}):
                        requested[label].add(key)
                        request_evidence.setdefault(key, {})[label] = row["requested"][skill]
    demand = ranked(requested)
    demand_rows = [
        dict(
            name=name,
            support=len(requested[name]),
            ids=sorted(requested[name]),
            confidence=confidence_for(requested[name], len(analysed)),
        )
        for name in demand
    ]
    all_skills = ranked(skills)
    for name in all_skills:
        count = len(skills[name])
        add(
            f"{name} mentioned in {count} {'ad' if count == 1 else 'ads'}",
            skills[name],
            len(analysed),
            "Skills",
        )
    if len(analysed) < n:
        warnings.append(f"Skill extraction covered {len(analysed)} of {n} ads.")
    if fallback:
        warnings.append(
            f"Used keyword matching alone for {len(fallback)} ads without model results."
        )
    if not skills:
        warnings.append(
            "No verified skill mentions in the available text. Full postings may list additional requirements."
        )

    return SkillStats(len(analysed), len(fallback), demand_rows, skill_evidence, request_evidence)
