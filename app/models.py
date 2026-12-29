"""Validated wire contracts and checkpoint data shared between workflow nodes."""

from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Money = Annotated[str, StringConstraints(pattern="^[A-Z]{3}$")]
MAX_SEARCH_RETRIES = 2


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    demo_mode: bool = True
    render: bool = False
    hourly_actions: int = Field(default=60, ge=1)
    google_api_key: str = ""
    model_name: str = "gemini-3.1-flash-lite"
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    database_url: str = ""
    session_secret: str = ""
    metrics_token: str = ""
    celery_broker_url: str = ""
    celery_result_backend: str = ""


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Request(Contract):
    role: str = ""
    location: str = ""
    country: str = ""
    currency: str = ""
    constraints: str = ""
    questions: list[Text] = Field(default_factory=list, max_length=3)


class Titles(Contract):
    variants: list[Text] = Field(min_length=1, max_length=5)


class Plan(Titles):
    location: Text
    country: Annotated[str, StringConstraints(pattern="^[a-z]{2}$")]
    days: int = Field(default=30, ge=1, le=90)
    target: int = Field(default=50, ge=1, le=250)
    expand_dates: bool = True


class Observation(Contract):
    id: str
    skills: list[str]
    requested_skills: list[str]
    employer: str
    posted: str
    pay_excerpt: str


class Extraction(Contract):
    rows: list[Observation]


class Insight(Contract):
    category: Literal["Demand", "Employers", "Compensation", "Skills"]
    finding: str
    confidence: Literal["High", "Medium", "Low"]
    support: int
    denominator: int
    ids: list[str]


class Recommendations(Contract):
    title: str
    annual_band: tuple[float, float] | None
    skills: list[str]


class Outlook(Contract):
    label: Literal["Favourable", "Competitive", "Hard to fill"]
    reason: str
    explanation: str


class PayDistribution(Contract):
    count: int
    p25: float
    median: float
    p75: float
    caveat: str = ""


class Exchange(Contract):
    questions: list[Text]
    answers: list[Text]


class SearchRound(Contract):
    attempt: int = Field(ge=0, le=MAX_SEARCH_RETRIES)
    queries: list[str]
    days: int
    fetched: int
    added: int
    total: int
    failed: bool


class RunNotes(Contract):
    date_coverage: str = ""
    source: str
    retrieved: str
    request: str
    currency: Money
    exchanges: list[Exchange]
    plan_review: str
    plans: list[Plan]
    attempts: list[dict]
    rounds: list[SearchRound]
    target: int
    relevant: int
    analysed: int
    skill_matches: int
    keyword_only: int
    retries: int = Field(ge=0, le=MAX_SEARCH_RETRIES)
    stop_reason: str
    assumptions: list[str]
    warnings: list[str]


class SkillDemand(Contract):
    name: str
    support: int
    ids: list[str]
    confidence: Literal["High", "Medium", "Low"]


class MarketBrief(Contract):
    requested_skills: list[SkillDemand] = Field(default_factory=list)
    compensation: PayDistribution | None
    summary: str
    insights: list[Insight] = Field(min_length=1)
    recommendations: Recommendations
    hiring_outlook: Outlook
    run_notes: RunNotes
    evidence: dict


class NoEvidence(Contract):
    summary: str
    run_notes: RunNotes
    evidence: dict = Field(default_factory=dict)


def merge_batches(left: dict, right: dict) -> dict:
    """Allow replay of identical batches but reject conflicting worker results."""
    for key in left.keys() & right.keys():
        if left[key] != right[key]:
            raise ValueError("Conflicting analysis for the same batch")
    return left | right


# Persist ordinary JSON values so a new process can read the checkpoint.
class State(TypedDict, total=False):
    text: str
    review: bool
    preference: str
    request: dict
    exchanges: list[dict]
    plan: dict
    history: list[dict]
    attempt: int
    calls: list[dict]
    log: list[dict]
    jobs: dict[str, dict]
    seen: list[str]
    stop: bool
    batches: Annotated[dict[str, list[dict]], merge_batches]
    result: dict
    status: str
    message: str
