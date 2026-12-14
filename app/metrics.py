import re
import unicodedata
from collections import defaultdict
from html import escape
from datetime import UTC, datetime
from statistics import median, quantiles

from .models import MAX_SEARCH_RETRIES, Insight, MarketBrief, NoEvidence, RunNotes, SearchRound
from .providers import CURRENCIES, MARKETS


_CASING = {s.casefold(): s for s in (
    "AI ML NLP LLM QA UI UX SQL AWS HR IT SRE CTO CEO CFO COO RN USA US UK UAE NYC "
    "II III IV DevOps MLOps iOS JavaScript TypeScript Node.js .NET C++ C# API SAP PHP"
).split()}


def display_name(value):
    def word(match):
        token = match[0]
        if token.casefold() in _CASING:
            return _CASING[token.casefold()]
        if token.isupper() and len(token) > 4:
            return token.capitalize()
        return token[:1].upper() + token[1:]
    return re.sub(r"[.\w+#]+", word, " ".join(value.split()))


def report_identity(notes, run):
    plan = notes["plans"][-1]
    role = display_name(plan["variants"][0])
    country = MARKETS.get(plan["country"], (plan["country"].upper(),))[0]
    place = (plan.get("location") or "").strip()
    aliases = {country.casefold(), plan["country"]}
    if plan["country"] == "us":
        aliases.update({"usa", "united states of america"})
    if plan["country"] == "gb":
        aliases.add("uk")
    if plan["country"] == "in":
        aliases.update({"pan india", "pan-india", "all india"})
    if place.casefold() in {"", "null", "none", "unknown", "n/a", "undefined"} | aliases:
        place = country
    location = display_name(place)
    if location.split(",")[-1].strip().casefold() not in aliases:
        location += ", " + country

    def slug(text):
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        return re.sub(r"[^a-z0-9]+", "-", text.lower())[:48].strip("-")

    date = slug(notes["retrieved"][:10])
    filename = f"{slug(role) or 'market'}-{slug(location) or 'brief'}-{date}-{slug(run)[:10]}"
    return dict(role=role, location=location, filename=filename)


def search_rounds(events):
    """One expansion can fetch several pages. Count only rounds that reached the tool."""
    groups = defaultdict(list)
    for event in events:
        groups[event["attempt"]].append(event)
    total, rounds = 0, []
    for attempt, calls in sorted(groups.items()):
        added = sum(call["added"] for call in calls)
        total += added
        rounds.append(SearchRound(
            attempt=attempt, queries=list(dict.fromkeys(call["query"] for call in calls)),
            days=calls[0]["days"], fetched=sum(call.get("fetched", 0) for call in calls),
            added=added, total=total, failed=any(call.get("failed") for call in calls)))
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
        coverage = (f"Posting dates in this sample: {span} "
                    f"({len(dates)} distinct {'date' if len(dates) == 1 else 'dates'} "
                    f"in a {plan['days']}-day search).")
        if len(dates) == 1 and plan["days"] > 1:
            warnings.append("All retained ads have one posting date. Other days may have vacancies.")
    if any(e.get("order") == "relevance" for e in s["log"]):
        coverage += " Sampled by date and relevance. Counts do not cover every vacancy."
    ahead = sum(bool(job.get("timestamp_ahead")) for job in jobs.values())
    if ahead:
        warnings.append(f"{ahead} of {n} ads had timestamps up to six hours ahead of retrieval. "
                        "They count as less than a day old. Exact posting times are uncertain.")
    if n < target:
        warnings.insert(0, f"Only {n} of {target} target postings found.")
    if s["stop"]:
        warnings.append(s.get("message", "Search stopped early due to a provider failure."))
    for event in s["log"]:
        if event.get("failed"):
            detail = event.get("error", "provider error")
            warnings.append(f"{event['query']} page {event['page']} could not be retrieved ({detail}).")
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
        review = "Approved without changes." if not edits else "Approved after editing " + ", ".join(edits) + "."
    return RunNotes(
        date_coverage=coverage.strip(),
        source="Synthetic demo" if demo else "The Adzuna API (https://www.adzuna.co.uk/)",
        retrieved=datetime.now(UTC).isoformat(), request=s["text"], currency=currency,
        exchanges=s.get("exchanges", []), plan_review=review, plans=s["history"], attempts=s["log"], rounds=rounds,
        target=target, relevant=n, analysed=analysed, skill_matches=skill_matches,
        keyword_only=keyword_only, retries=retries, stop_reason=reason,
        warnings=warnings, assumptions=assumptions)


def build_empty(s, demo):
    plan = s["plan"]
    fetched = sum(event.get("fetched", 0) for event in s["log"])
    return NoEvidence(
        summary=f"No matching ads retained for {plan['variants'][0]} in {plan['location']}. "
                f"The search fetched {fetched} records across all attempts. "
                "This sample cannot establish whether vacancies exist.",
        run_notes=run_notes(s, demo))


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

    groups = defaultdict(list)
    for key, job in jobs.items():
        if job["employer"] and job["description"]:
            groups[job["employer"].casefold(), job["description"].casefold()].append(key)
    repeated = max(groups.values(), key=len, default=[])
    concentrated = len(repeated) >= 5 and len(repeated)*2 >= n
    if concentrated:
        company = jobs[repeated[0]]["employer"]
        locations = len({jobs[k]["location"] for k in repeated})
        warnings.append(f"{company} accounts for {len(repeated)} of {n} ads with identical text across "
                        f"{locations} location labels. These may represent one campaign. "
                        "Ad counts do not establish the number of distinct vacancies.")

    single_date = plan["days"] > 1 and len({j["posted"] for j in jobs.values()}) == 1

    def confidence_for(ids, denominator):
        count = len(ids)
        coverage = denominator / n
        confidence = "Low"
        if count >= 30 and coverage >= .7 and not s["stop"] and n >= plan["target"] and not concentrated and not single_date:
            confidence = "High"
        elif count >= 10 and coverage >= .4:
            confidence = "Medium"
        return confidence

    def add(finding, ids, denominator=n, category="Demand"):
        insights.append(Insight(category=category, finding=finding, ids=sorted(ids), support=len(ids),
                                denominator=denominator, confidence=confidence_for(ids, denominator)))

    add(f"{n} matching ad records over {plan['days']} days", jobs)
    week = [k for k, r in jobs.items() if r["age"] < 7]
    month = [k for k, r in jobs.items() if r["age"] < 30]
    if plan["days"] >= 7:
        add(f"{len(week)} posted in the last week", week)
    if plan["days"] >= 30:
        add(f"{len(month)} posted in the last 30 days", month)
    employers, skills = defaultdict(set), defaultdict(set)
    for key, job in jobs.items():
        if job["employer"]:
            employers[job["employer"].strip().casefold()].add(key)

    def ranked(groups):
        return sorted(groups, key=lambda k: (-len(groups[k]), k.casefold()))

    for name in ranked(employers)[:5]:
        add(f"{jobs[min(employers[name])]['employer']} posted {len(employers[name])} ads", employers[name], category="Employers")
    paid = [k for k, r in jobs.items() if r["disclosed"] and (r["low"] or r["high"])]
    add(f"{len(paid)/n:.1%} disclosed pay", paid, category="Compensation")
    pay = {k: midpoint(jobs[k]) for k in paid if midpoint(jobs[k]) is not None}
    band = None
    compensation = None
    if pay:
        values = list(pay.values())
        q1, mid, q3 = (quantiles(values, n=4, method="inclusive") if len(values) > 1
                       else [median(values)]*3)
        add(f"{len(pay)} ads supplied usable pay figures", pay, category="Compensation")
        same = max(([k for k in group if k in pay] for group in groups.values()), key=len, default=[])
        caveat = ""
        if len(same) >= 5 and len(same)*2 >= len(pay):
            caveat = (f"{jobs[same[0]]['employer']} supplied {len(same)} of {len(pay)} pay figures "
                      "from ads with identical text. Treat this distribution as descriptive only.")
            warnings.append(caveat)
        compensation = dict(count=len(pay), p25=q1, median=mid, p75=q3, caveat=caveat)
        if len(values) >= 5 and not caveat:
            band = (q1, q3)
    if len(pay) < 5:
        warnings.append("Fewer than five comparable salaries. Salary band withheld.")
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
                    if skill.casefold() in {"instant pay", "instant payout", "sign-on bonus", "daily pay"}:
                        continue
                    label = {"cdl-a": "CDL-A", "otr": "OTR"}.get(skill.casefold(), skill)
                    skills[label].add(key)
                    skill_evidence.setdefault(key, {})[label] = row["mentions"].get(skill, skill)
                    if skill in row.get("requested", {}):
                        requested[label].add(key)
                        request_evidence.setdefault(key, {})[label] = row["requested"][skill]
    demand = ranked(requested)
    demand_rows = [dict(name=name, support=len(requested[name]), ids=sorted(requested[name]),
                        confidence=confidence_for(requested[name], len(analysed))) for name in demand]
    all_skills = ranked(skills)
    for name in all_skills:
        count = len(skills[name])
        add(f"{name} mentioned in {count} {'ad' if count == 1 else 'ads'}", skills[name], len(analysed), "Skills")
    if len(analysed) < n:
        warnings.append(f"Skill extraction covered {len(analysed)} of {n} ads.")
    if fallback:
        warnings.append(f"Used keyword matching alone for {len(fallback)} ads without model results.")
    if not skills:
        warnings.append("No verified skill mentions in the available text. Full postings may list additional requirements.")

    firms = sum(bool(ids.intersection(month)) for ids in employers.values())
    label = "Competitive"
    limited = single_date or len(month) < 10 or s["stop"] or plan["days"] < 30 or n < plan["target"]
    if not limited and len(month) >= 40 and firms >= 15 and len(week)*2 >= len(month):
        label = "Hard to fill"
    elif (not limited and 10 <= len(month) < 20 and firms <= 5 and len(week)*4 < len(month)
          and sum(bool(jobs[k]["employer"]) for k in month) >= .8*len(month)):
        label = "Favourable"
    reason = (f"{len(month)} ads from {firms} known employers over {min(30, plan['days'])} days, "
              f"{len(week)} in the last {min(7, plan['days'])} days.")
    if limited:
        reason += " Provisional due to limited coverage."
    explanation = {
        "Hard to fill": "At least 40 ads in 30 days, 15 or more employers and at least half the ads posted in the last week suggest strong competition.",
        "Competitive": "The sample is too limited for a firm assessment." if limited else "Hiring activity falls between the low and high competition thresholds.",
        "Favourable": "Fewer than 20 recent ads, at most five employers and low weekly activity suggest limited hiring competition."
    }[label]
    explanation += " This is a sample of advertisements. Candidate availability was not measured."
    if concentrated:
        explanation += f" Repeated ads from {company} may overstate demand."
    title = plan["variants"][0]
    notes = run_notes(s, demo, len(analysed), len(skill_evidence), len(fallback), warnings)
    summary = (f"{'Synthetic sample of' if demo else 'Found'} {n} matching ads for {title} "
               f"in {plan['location']} over {plan['days']} days. "
               f"{len(paid)} disclose pay and {len(pay)} have usable pay figures.")
    if n < plan["target"]:
        summary += f" The sample fell short of the {plan['target']}-posting target."
    elif concentrated:
        summary += f" Repeated ads from {company} may skew the results."
    elif demand:
        summary += f" {demand[0]} was among the most requested skills."
    return MarketBrief(
        requested_skills=demand_rows,
        summary=summary, insights=insights, compensation=compensation,
        hiring_outlook=dict(label=label, reason=reason, explanation=explanation),
        recommendations=dict(title=title, annual_band=band, skills=demand[:5]),
        run_notes=notes,
        evidence={k: {a: b for a, b in r.items() if a != "description"} |
                  {"skill_mentions": skill_evidence.get(k, {}),
                   "requested_skills": request_evidence.get(k, {})} for k, r in jobs.items()})


def plain(text):
    """Keep user answers and provider text from adding Markdown or HTML."""
    return re.sub(r"([\\*_\[\]])", r"\\\1", escape(" ".join(text.split()), quote=False))


def markdown(brief):
    notes = brief["run_notes"]
    identity = report_identity(notes, "")
    lines = [f"# {plain(identity['role'])} · {plain(identity['location'])}", "",
             "Talent Market Scout", "", "## Summary", "", plain(brief["summary"])]
    appendix = []
    if notes.get("date_coverage"):
        lines += ["", notes["date_coverage"]]
    if "insights" in brief:
        lines += ["", "## Insights", ""]
        if "requested_skills" in brief:
            lines += ["### Most-requested skills", "",
                      "Required, preferred or used in stated duties. Each posting counts once per skill.", ""]
            for index, skill in enumerate(brief["requested_skills"]):
                line = f"- {plain(skill['name'])} — {skill['support']}/{notes['analysed']} ads ({skill['confidence']})"
                if index < 5:
                    lines.append(line)
                if len(brief["requested_skills"]) > 5:
                    if index == 0:
                        appendix += ["### All requested skills", ""]
                    appendix.append(line)
            if not brief["requested_skills"]:
                lines.append("No requests verified in the available text.")
        group = None
        for item in brief["insights"]:
            line = f"- {plain(item['finding'])} ({item['confidence']}, {item['support']}/{item['denominator']})"
            if item.get("category") == "Skills":
                if group != "Skills":
                    appendix += ["", "### All distinct skill mentions", ""]
                group = "Skills"
                appendix.append(line)
                continue
            if item.get("category") != group:
                group = item["category"]
                lines += ["", f"### {group}", ""]
                dist = brief.get("compensation")
                if group == "Compensation" and dist:
                    lines += [f"Annualized pay in {notes['currency']} across {dist['count']} ads", "",
                              "| 25th percentile | Median (50th) | 75th percentile |", "|---:|---:|---:|",
                              f"| {dist['p25']:,.0f} | {dist['median']:,.0f} | {dist['p75']:,.0f} |", ""]
                    if dist["caveat"]:
                        lines += [plain(dist["caveat"]), ""]
            lines.append(line)
        rec, outlook = brief["recommendations"], brief["hiring_outlook"]
        band = rec["annual_band"]
        pay = f"{notes['currency']} {band[0]:,.0f}–{band[1]:,.0f}" if band else "Insufficient evidence"
        lines += ["", "## Recommendations", "", f"- **Suggested job title** — {plain(display_name(rec['title']))}",
                  f"- **Annual salary band** — {pay}",
                  "- **Skills to highlight** — " + (plain(", ".join(rec["skills"])) or "None verified"),
              "", "## Hiring outlook", "", outlook["label"] + " — " + outlook["reason"],
              "", plain(outlook.get("explanation", ""))]
    plan = notes["plans"][-1]
    lines += ["", "## Run notes", "", f"- Original request — {plain(notes['request'])}",
              f"- Search — {plain(', '.join(plan['variants']))} in {plain(plan['location'])}",
              f"- Plan review — {notes.get('plan_review', 'Not recorded')}",
              f"- Postings analysed — {notes['analysed']} (target {plan['target']})",
              f"- Search retries — {notes['retries']} of {MAX_SEARCH_RETRIES}",
              f"- Source — {notes['source']} · {notes['retrieved']}", "",
              notes.get("stop_reason", ""), "", "### Questions and answers", ""]
    if not notes["exchanges"]:
        lines.append("No clarification needed.")
    for turn in notes["exchanges"]:
        for question, answer in zip(turn["questions"], turn["answers"]):
            lines += [f"- **Question** — {plain(question)}", f"  - **Answer** — {plain(answer)}"]
    lines += ["", "### Search history", ""]
    for row in search_rounds(notes["attempts"]):
        name = f"Retry {row.attempt}" if row.attempt else "Initial search"
        lines.append(f"- **{name}** — {plain(', '.join(row.queries))} · {row.days} days · "
                     f"{row.fetched} fetched · {row.added} new matches · {row.total} total"
                     + (" · provider error" if row.failed else ""))
    for heading, items in (("Assumptions", notes["assumptions"]), ("Limitations", notes["warnings"])):
        if items:
            lines += ["", f"### {heading}", "", *[f"- {plain(text)}" for text in items]]
    lines += ["", "See the companion JSON for posting IDs and individual search calls."]
    if appendix:
        lines += ["", "## Appendix · Skill evidence", "", *appendix]
    return "\n".join(lines) + "\n"
