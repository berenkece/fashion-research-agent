from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from src.models.query import Line, SeasonRef, SeasonType  # SeasonRef lives in query.py


class BrandLine(BaseModel):
    brand_id: str
    line: Line
    # None = the line existed but its start is not recorded in the seed.
    # Keeps "line did not exist" apart from "we don't know" (D6 outcomes).
    active_from: date | None = None
    active_to: date | None = None
    note: str
    source_url: str
    last_verified: date

    @model_validator(mode="after")
    def validate_dates(self) -> "BrandLine":
        if self.active_from and self.active_to and self.active_to < self.active_from:
            raise ValueError("active_to must not be before active_from")
        return self


class LineAlias(BaseModel):
    """A name that only refers to some of a house's lines (e.g. a menswear label)."""

    name: str
    lines: list[Line] = Field(min_length=1)


class Brand(BaseModel):
    brand_id: str
    name: str
    aliases: list[str] = Field(default_factory=list)  # names for the whole house
    # Names tied to specific lines: they identify the brand, but a page under one of
    # them is evidence only for those lines (a menswear label is not womenswear evidence).
    line_aliases: list[LineAlias] = Field(default_factory=list)
    # The name runway databases list the house under (Vogue Runway style); None = `name`.
    runway_name: str | None = None
    country: str | None = None
    # The house's own websites; pages there count as official tier-1 sources (D8).
    official_domains: list[str] = Field(default_factory=list)
    source_url: str
    last_verified: date

    def all_names(self) -> list[str]:
        """Every name that identifies the house: name, aliases, line aliases."""
        return [self.name, *self.aliases, *(alias.name for alias in self.line_aliases)]

    def names_for_line(self, line: Line | None) -> list[str]:
        """Names a page may use for this house when the task is about `line`
        (all names when the line is not known)."""
        scoped = [alias.name for alias in self.line_aliases if line is None or line in alias.lines]
        return [self.name, *self.aliases, *scoped]

    def other_line_names(self, line: Line | None) -> dict[str, list[Line]]:
        """Line aliases that do NOT cover `line`, with the lines they do cover."""
        if line is None:
            return {}
        return {alias.name: list(alias.lines) for alias in self.line_aliases if line not in alias.lines}


class CreativeDirector(BaseModel):
    director_id: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    biography: str | None = None
    source_url: str
    last_verified: date


class BrandTenure(BaseModel):
    brand_id: str
    director_ids: list[str] = Field(min_length=1)
    role: Literal["creative_director", "interim", "studio"]
    lines: list[Line] = Field(min_length=1)
    start_date: date
    end_date: date | None = None
    first_collection: SeasonRef | None = None
    last_collection: SeasonRef | None = None
    # Neutral, sourced context surfaced when the last collection is queried.
    last_collection_note: str | None = None
    source_url: str
    last_verified: date

    @model_validator(mode="after")
    def validate_dates(self) -> "BrandTenure":
        if self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date")
        if (
            self.first_collection
            and self.last_collection
            and self.last_collection.year < self.first_collection.year
        ):
            raise ValueError("last_collection must not be before first_collection")
        return self


class Collection(BaseModel):
    collection_id: str
    brand_id: str
    director_ids: list[str]
    collection_name: str
    line: Line
    season_type: SeasonType
    season_year: int = Field(ge=1)
    show_date: date | None = None
    location: str | None = None
    status: Literal["announced", "shown"]
    aliases: list[str] = Field(default_factory=list)


class Source(BaseModel):
    source_id: str
    collection_id: str | None = None
    title: str
    publisher: str
    url: str
    publication_date: date | None = None
    source_type: str
    tier: int = Field(ge=1, le=3)
    retrieved_at: datetime


ClaimStatus = Literal["verified", "single_source", "conflicting", "unverified"]


class Claim(BaseModel):
    text: str
    kind: Literal["fact", "interpretation"]
    source_ids: list[str] = Field(default_factory=list)
    status: ClaimStatus
    # Where it comes from: web sources, the curated seed (D4, source of truth for
    # tenures), or the model's own analysis ("Analysis (AI interpretation)", D11).
    origin: Literal["web", "seed", "ai"] = "web"
    # Interpretation taken from a source: a critic's view, the house's own framing (D8),
    # or what the designer says about their own work.
    attribution: Literal["critic", "house", "designer"] | None = None
    notes: list[str] = Field(default_factory=list)  # e.g. why it is conflicting

    @model_validator(mode="after")
    def facts_need_sources(self) -> "Claim":
        # Hard rule: every factual claim carries source_ids (D8).
        if self.kind == "fact" and not self.source_ids:
            raise ValueError("a fact claim needs at least one source_id")
        return self


class ImageReference(BaseModel):
    image_id: str
    collection_id: str | None = None
    image_url: str
    source_url: str
    caption: str
    verification_status: Literal["verified", "unverified"]
    verification_reason: str
    # M7: what the image shows and how it was found.
    subject: str = ""  # "Dior Fall/Winter 2016", or a fallback key such as the designer
    target: str | None = None  # the query target (comparison side) it was searched for
    fallback_note: str | None = None  # set when a fallback key was used: "not from this collection"
    source_title: str = ""
    source_publisher: str = ""
    source_tier: int | None = None
