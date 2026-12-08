"""Research plan and evidence types shared by planner, web_research and validator."""

from typing import Literal

from pydantic import BaseModel, Field

from src.models.collection import Source
from src.models.query import Line, SeasonType
from src.tools.web_search import SearchResult

TaskKind = Literal["collection", "person", "brand_period", "brand_director_era", "brand", "general_topic"]

# How a kept page relates to one task:
# - counted: about this task; counts toward coverage (D8 status rules)
# - season_unconfirmed: collection task, but the URL/title does not say which season;
#   shown as context, not counted
# - background: period task, but the page names no year/decade in the period; shown, not counted
EvidenceStatus = Literal["counted", "season_unconfirmed", "background"]


class SiteSearch(BaseModel):
    """A query restricted to given sites (the house's official domains, D8 v5)."""

    query: str
    domains: list[str] = Field(min_length=1)


class SearchTask(BaseModel):
    task_id: str
    target_index: int | None  # None for general_topic
    kind: TaskKind
    description: str
    # Round 0 runs first; round n runs on retry n only if the task is still insufficient.
    query_rounds: list[list[str]] = Field(min_length=1)
    # Run in the first round next to query_rounds[0], each restricted to its domains:
    # official house sites are looked up first for facts (D8).
    site_searches: list[SiteSearch] = Field(default_factory=list)
    # Run in the first round on the tier-1/2 press only: runway reviews, which name the collections.
    press_queries: list[str] = Field(default_factory=list)
    # Relevance: the page must mention at least one term of every group.
    required_terms: list[list[str]] = Field(default_factory=list)
    # Collection tasks: the season(s) the page's URL/title must name to count.
    seasons: list[SeasonType] = Field(default_factory=list)
    season_year: int | None = None
    line: Line | None = None
    # Period tasks: a page counts only if it names a year/decade in this range.
    year_from: int | None = None
    year_to: int | None = None
    # Names that put a page on another line (URL/title), with that line: such a
    # page is rejected ("Dior Homme" -> "menswear" for a womenswear task). From seed data.
    excluded_terms: dict[str, str] = Field(default_factory=dict)


class ImageStep(BaseModel):
    """One try in a target's image chain (M7). Step 0 is the target itself; later
    steps are fallbacks to the next most relevant key (designer, house).

    Person, house, era and period reports (user, 2026-12-04): one `identity` image (the
    person or the house) first, then `design` images: the collections the report's
    sources name, else the designer's or house's runway."""

    role: Literal["identity", "design"] = "design"
    level: int
    subject: str  # what the image shows: "Dior Fall/Winter 2016", "Lucie Meier & Serge Ruffieux"
    query: str
    # D9: the source page title must name one term of every group (brand, designer).
    required_terms: list[list[str]] = Field(default_factory=list)
    seasons: list[SeasonType] = Field(default_factory=list)  # and this season/year/line, when set
    season_year: int | None = None
    line: Line | None = None
    year_from: int | None = None  # or a year/decade in this range, when set
    year_to: int | None = None
    excluded_terms: dict[str, str] = Field(default_factory=dict)  # another line's name -> rejected
    fallback_note: str | None = None  # caption note when this step is used: "not from this collection"


class ImageChain(BaseModel):
    target_index: int | None  # None for general_topic
    label: str  # the target's label (comparison side)
    steps: list[ImageStep] = Field(min_length=1)


class ResearchPlan(BaseModel):
    tasks: list[SearchTask] = Field(default_factory=list)
    image_chains: list[ImageChain] = Field(default_factory=list)  # one per target (M7)
    notes: list[str] = Field(default_factory=list)


class RetrievedResult(BaseModel):
    task_id: str
    query: str
    round: int
    result: SearchResult


class EvidenceItem(BaseModel):
    """A kept, classified source plus the text M5 will extract claims from."""

    source: Source
    task_ids: list[str]
    content: str = ""
    matched_terms: list[str] = Field(default_factory=list)
    score: float | None = None
    status_by_task: dict[str, EvidenceStatus] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)  # why a page is context only

    def counts_for(self, task_id: str) -> bool:
        return self.status_by_task.get(task_id) == "counted"


class RejectedResult(BaseModel):
    url: str
    title: str
    task_id: str
    reason: str


class TaskCoverage(BaseModel):
    task_id: str
    sufficient: bool
    strong_publishers: list[str] = Field(default_factory=list)  # distinct tier-1/2 publishers
    # Strong publishers that are not a house's own site; `sufficient` needs >= 1 (D8 v5).
    independent_publishers: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)  # counted toward coverage
    context_source_ids: list[str] = Field(default_factory=list)  # shown, not counted
    note: str
