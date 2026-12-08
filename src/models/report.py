from datetime import date

from pydantic import BaseModel, Field

from src.models.collection import Claim, ImageReference, Source
from src.models.comparison import Comparison
from src.models.query import ResearchIntent


class ReportSection(BaseModel):
    title: str
    claims: list[Claim] = Field(default_factory=list)
    # "Analysis (AI interpretation)" paragraphs, kept apart from sourced claims (D11).
    analysis: list[Claim] = Field(default_factory=list)
    # Split reports: one subsection per tenure (periods, D6) or per target (comparison).
    subsections: list["ReportSection"] = Field(default_factory=list)
    note: str | None = None  # shown when the section has nothing else

    def is_empty(self) -> bool:
        return not (self.claims or self.analysis or any(not s.is_empty() for s in self.subsections))


class KeyFact(BaseModel):
    label: str  # "House", "Line", "Creative director", "Venue · Date"
    value: str
    source_ids: list[str] = Field(default_factory=list)  # empty = from the query or tenure data


class TimelineEntry(BaseModel):
    when: str  # "1996–2011", "2011"
    text: str  # "Dior · creative director", "Dismissed by Dior"
    highlight: bool = False  # e.g. a dismissal
    source_ids: list[str] = Field(default_factory=list)


class TenureBand(BaseModel):
    label: str  # "Gianfranco Ferré"
    years: str  # "1990–1996"
    year_from: int
    year_to: int
    lines: list[str] = Field(default_factory=list)


class SideHeader(BaseModel):
    """One side of a comparison: "A · Dior 1996–2011" / "GALLIANO"."""

    label: str  # the target's label (matches comparison sides)
    headline: str
    period: str = ""
    years: float | None = None  # tenure length, for the uneven-evidence bars


class ReportHeader(BaseModel):
    """What the first page shows (M7.5). Built from the query, tenure data and sourced claims;
    the PDF uses only the parts that have content."""

    kind_label: str
    headline: str
    subtitle: str | None = None
    status: str | None = None  # "announced" when the season is not shown yet (D1)
    status_note: str | None = None
    context_label: str | None = None  # "Houses covered", "“This season” resolved as"
    context_values: list[str] = Field(default_factory=list)
    key_facts: list[KeyFact] = Field(default_factory=list)
    timeline: list[TimelineEntry] = Field(default_factory=list)
    tenures: list[TenureBand] = Field(default_factory=list)
    sides: list[SideHeader] = Field(default_factory=list)
    uneven: bool = False  # sides' tenures differ by >= 3x


class ResearchReport(BaseModel):
    title: str
    intent: ResearchIntent
    header: ReportHeader | None = None
    raw_query: str = ""
    as_of_date: date | None = None
    notices: list[str] = Field(default_factory=list)  # shown on top, e.g. "announced, not shown yet" (D1)
    sections: list[ReportSection] = Field(default_factory=list)
    comparison: Comparison | None = None  # only for comparison queries (M6)
    sources: list[Source] = Field(default_factory=list)  # counted evidence + seed sources
    context_sources: list[Source] = Field(default_factory=list)  # shown, not counted toward verification
    images: list[ImageReference] = Field(default_factory=list)
    gaps_and_conflicts: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
