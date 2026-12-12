"""Keep only skill names traceable to a literal title or snippet mention."""
import re


# This list supplements the open-ended model extraction when snippets contain
# tools or activities without an explicit qualifications section.
TERMS = {
    "SQL": ("sql",), "Python": ("python",), "Excel": ("excel", "microsoft excel"),
    "Power BI": ("power bi", "powerbi"), "Tableau": ("tableau",),
    "Salesforce": ("salesforce",), "PostgreSQL": ("postgres", "postgresql"),
    "JavaScript": ("javascript", "js"), "Kubernetes": ("kubernetes", "k8s"),
    "AWS": ("aws", "amazon web services"), "ETL": ("etl",),
    "Data integration": ("data integration",), "Data quality": ("data quality",),
    "Data management": ("data management",), "Data governance": ("data governance",),
    "Data visualization": ("data visualization", "data visualisation", "interactive visualizations"),
    "Dashboard development": ("dashboard development", "building dashboards"),
    "Reporting": ("reporting", "financial reporting", "business reporting"),
    "Process automation": ("process automation",), "Statistical analysis": ("statistical analysis",),
    "Business intelligence": ("business intelligence",), "Data modeling": ("data modeling", "data modelling"),
}
ALIASES = {alias: name for name, aliases in TERMS.items() for alias in aliases}


def mentions(job, suggestions):
    """Return one literal excerpt per canonical skill, even on a model outage."""
    fields = [job.get("title") or "", job.get("description") or ""]
    matches = {}
    candidates = dict(ALIASES)
    for term in suggestions:
        term = " ".join(term.split()).casefold()
        if term in {"r", "c"}:
            candidates[term.upper()] = term.upper()
        elif 2 <= len(term) <= 70:
            candidates.setdefault(term, term.capitalize())
    for term, name in candidates.items():
        # Avoid substring matches such as Java in JavaScript or SQL in NoSQL.
        pattern = r"(?<!\w)" + re.escape(term).replace(r"\ ", r"\s+") + r"(?!\w)"
        for text in fields:
            match = re.search(pattern, text, re.I if len(term) > 1 else 0)
            if not match:
                continue
            if term == "reporting" and re.match(r"\s+(to|directly|into|on)\b", text[match.end():], re.I):
                continue
            if term == "excel" and match[0] == "excel":
                continue
            matches.setdefault(name, match[0])
            break
    return matches
