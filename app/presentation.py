"""Human-readable report labels and Markdown generated from saved evidence."""

import re
import unicodedata
from html import escape

from .markets import MARKETS
from .models import MAX_SEARCH_RETRIES
from .notes import search_rounds

_CASING = {
    s.casefold(): s
    for s in [
        "AI",
        "ML",
        "NLP",
        "LLM",
        "QA",
        "UI",
        "UX",
        "SQL",
        "AWS",
        "HR",
        "IT",
        "SRE",
        "CTO",
        "CEO",
        "CFO",
        "COO",
        "RN",
        "USA",
        "US",
        "UK",
        "UAE",
        "NYC",
        "II",
        "III",
        "IV",
        "DevOps",
        "MLOps",
        "iOS",
        "JavaScript",
        "TypeScript",
        "Node.js",
        ".NET",
        "C++",
        "C#",
        "API",
        "SAP",
        "PHP",
    ]
}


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


def prepare_report(response: dict, notes: dict, run: str) -> None:
    """Attach display fields to the response without editing checkpoint data."""
    # Keep both exports available after the host goes idle.
    identity = report_identity(notes, run)
    response["identity"] = identity
    plan = notes["plans"][-1]
    result = response["result"].copy()
    original = f"{plan['variants'][0]} in {plan.get('location', '')}"
    result["summary"] = result["summary"].replace(
        original, f"{identity['role']} in {identity['location']}", 1
    )
    if rec := result.get("recommendations"):
        result["recommendations"] = dict(rec, title=display_name(rec["title"]))
    response["result"] = result
    response["markdown"] = markdown(result)


def plain(text):
    """Keep user answers and provider text from adding Markdown or HTML."""
    return re.sub(r"([\\*_\[\]])", r"\\\1", escape(" ".join(text.split()), quote=False))


def markdown(brief):
    notes = brief["run_notes"]
    identity = report_identity(notes, "")
    lines = [
        f"# {plain(identity['role'])} · {plain(identity['location'])}",
        "",
        "Talent Market Scout",
        "",
        "## Summary",
        "",
        plain(brief["summary"]),
    ]
    appendix = []
    if notes.get("date_coverage"):
        lines += ["", notes["date_coverage"]]
    if "insights" in brief:
        lines += ["", "## Insights", ""]
        if "requested_skills" in brief:
            lines += [
                "### Most-requested skills",
                "",
                "Required, preferred or used in stated duties. Each posting counts once per skill.",
                "",
            ]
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
                    lines += [
                        f"Annualized pay in {notes['currency']} across {dist['count']} ads",
                        "",
                        "| 25th percentile | Median (50th) | 75th percentile |",
                        "|---:|---:|---:|",
                        f"| {dist['p25']:,.0f} | {dist['median']:,.0f} | {dist['p75']:,.0f} |",
                        "",
                    ]
                    if dist["caveat"]:
                        lines += [plain(dist["caveat"]), ""]
            lines.append(line)
        rec, outlook = brief["recommendations"], brief["hiring_outlook"]
        band = rec["annual_band"]
        pay = (
            f"{notes['currency']} {band[0]:,.0f}–{band[1]:,.0f}"
            if band
            else "Insufficient evidence"
        )
        lines += [
            "",
            "## Recommendations",
            "",
            f"- **Suggested job title** — {plain(display_name(rec['title']))}",
            f"- **Annual salary band** — {pay}",
            "- **Skills to highlight** — " + (plain(", ".join(rec["skills"])) or "None verified"),
            "",
            "## Hiring outlook",
            "",
            outlook["label"] + " — " + outlook["reason"],
            "",
            plain(outlook.get("explanation", "")),
        ]
    plan = notes["plans"][-1]
    lines += [
        "",
        "## Run notes",
        "",
        f"- Original request — {plain(notes['request'])}",
        f"- Search — {plain(', '.join(plan['variants']))} in {plain(plan['location'])}",
        f"- Plan review — {notes.get('plan_review', 'Not recorded')}",
        f"- Postings analysed — {notes['analysed']} (target {plan['target']})",
        f"- Search retries — {notes['retries']} of {MAX_SEARCH_RETRIES}",
        f"- Source — {notes['source']} · {notes['retrieved']}",
        "",
        notes.get("stop_reason", ""),
        "",
        "### Questions and answers",
        "",
    ]
    if not notes["exchanges"]:
        lines.append("No clarification needed.")
    for turn in notes["exchanges"]:
        for question, answer in zip(turn["questions"], turn["answers"]):
            lines += [f"- **Question** — {plain(question)}", f"  - **Answer** — {plain(answer)}"]
    lines += ["", "### Search history", ""]
    for row in search_rounds(notes["attempts"]):
        name = f"Retry {row.attempt}" if row.attempt else "Initial search"
        lines.append(
            f"- **{name}** — {plain(', '.join(row.queries))} · {row.days} days · "
            f"{row.fetched} fetched · {row.added} new matches · {row.total} total"
            + (" · provider error" if row.failed else "")
        )
    for heading, items in (
        ("Assumptions", notes["assumptions"]),
        ("Limitations", notes["warnings"]),
    ):
        if items:
            lines += ["", f"### {heading}", "", *[f"- {plain(text)}" for text in items]]
    lines += ["", "See the companion JSON for posting IDs and individual search calls."]
    if appendix:
        lines += ["", "## Appendix · Skill evidence", "", *appendix]
    return "\n".join(lines) + "\n"
