"""Keep only skill names traceable to a literal title or snippet mention."""

import re

# This list supplements the open-ended model extraction when snippets contain
# tools or activities without an explicit qualifications section.
TERMS = {
    "SDLC": ("sdlc", "software development life cycle", "software development lifecycle"),
    "Agile": ("agile practices", "agile methodologies", "agile methodology", "agile development"),
    "Identity and access management": ("identity and access management", "iam"),
    "Master data management": ("master data management", "master data management (mdm)"),
    "Debugging": ("debugging", "debug software", "debug code"),
    "Code review": ("code review", "code reviews", "reviewing code"),
    "Unit testing": ("unit testing", "unit tests"),
    "Embedded software": ("embedded software",),
    "Software architecture": ("software architecture",),
    "System design": ("system design", "systems design"),
    "Distributed systems": ("distributed systems",),
    "CI/CD": ("ci/cd", "ci / cd", "continuous integration and continuous delivery"),
    "Java": ("java",),
    "C++": ("c++",),
    "C#": ("c#",),
    "Objective-C": ("objective-c", "objective c"),
    ".NET": (".net",),
    "TypeScript": ("typescript",),
    "Node.js": ("node.js", "nodejs"),
    "React": ("react.js", "reactjs"),
    "Angular": ("angular",),
    "Spring Boot": ("spring boot",),
    "Docker": ("docker",),
    "Linux": ("linux",),
    "Azure": ("azure", "microsoft azure"),
    "Google Cloud": ("google cloud", "gcp"),
    "REST API": ("rest api", "rest apis", "restful apis", "restful api"),
    "SQL Server": ("sql server",),
    "Git": ("git",),
    "Machine learning": ("machine learning",),
    "Generative AI": ("generative ai", "genai"),
    "Agentic AI": ("agentic ai",),
    "AI security": ("ai security",),
    "Data engineering": ("data engineering",),
    "Data structures": ("data structures",),
    "Algorithms": ("algorithms",),
    "SQL": ("sql",),
    "Python": ("python",),
    "Excel": ("excel", "microsoft excel"),
    "Power BI": ("power bi", "powerbi"),
    "Tableau": ("tableau",),
    "Salesforce": ("salesforce",),
    "PostgreSQL": ("postgres", "postgresql"),
    "JavaScript": ("javascript", "js"),
    "Kubernetes": ("kubernetes", "k8s"),
    "AWS": ("aws", "amazon web services"),
    "ETL": ("etl",),
    "Data integration": ("data integration",),
    "Data quality": ("data quality",),
    "Data management": ("data management",),
    "Data governance": ("data governance",),
    "Data visualization": (
        "data visualization",
        "data visualisation",
        "interactive visualizations",
    ),
    "Dashboard development": ("dashboard development", "building dashboards"),
    "Reporting": ("reporting", "financial reporting", "business reporting"),
    "Process automation": ("process automation",),
    "Statistical analysis": ("statistical analysis",),
    "Business intelligence": ("business intelligence",),
    "Data modeling": ("data modeling", "data modelling"),
}
ALIASES = {alias: name for name, aliases in TERMS.items() for alias in aliases}
LABELS = {name.casefold(): name for name in ("AI", "LLM", "APIs", "WPF", "MVVM", "LINQ", "WCF")}
LABELS.update({"llms": "LLM", "api": "APIs", "agile": "Agile"})


def mentions(job, suggestions, *, suggested_only=False):
    """Return one literal excerpt per canonical skill, even on a model outage."""
    fields = [job.get("title") or "", job.get("description") or ""]
    matches = {}
    candidates = dict(ALIASES)
    combined = " ".join(fields)
    if re.search(r"\bmaster data management\b", combined, re.IGNORECASE):
        candidates["mdm"] = "Master data management"
    if re.search(r"\bReact\b", combined):
        candidates["react"] = "React"
    selected = set()
    for term in suggestions:
        term = " ".join(term.split()).casefold()
        selected.add(term)
        if term in LABELS:
            candidates[term] = LABELS[term]
        elif term in {"r", "c"}:
            candidates[term.upper()] = term.upper()
        elif 2 <= len(term) <= 70:
            candidates.setdefault(term, term.capitalize())
    for term, name in candidates.items():
        if suggested_only and term.casefold() not in selected:
            continue
        # Avoid substring matches such as Java in JavaScript or SQL in NoSQL.
        pattern = r"(?<!\w)" + re.escape(term).replace(r"\ ", r"\s+") + r"(?!\w)"
        if term == "C":
            pattern = r"(?<![\w-])(?<!(?i:objective) )C(?![\w+#])"
        if term == "js":
            pattern = r"(?<!\.)" + pattern
        for text in fields:
            match = re.search(pattern, text, re.IGNORECASE if len(term) > 1 else 0)
            if not match:
                continue
            if term == "reporting" and re.match(
                r"\s+(to|directly|into|on)\b", text[match.end() :], re.IGNORECASE
            ):
                continue
            if term == "excel" and match[0] == "excel":
                continue
            matches.setdefault(name, match[0])
            break
    return matches
