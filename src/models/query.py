from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator

# D6: explicit resolver outcomes. "line didn't exist" and "we don't know"
# must never look the same.
ResolutionOutcome = Literal["resolved", "ambiguous", "conflict", "line_not_active", "unknown_in_seed"]


class ResearchIntent(StrEnum):
    COLLECTION = "collection"
    BRAND_OVERVIEW = "brand_overview"
    BRAND_PERIOD = "brand_period"
    PERSON_PROFILE = "person_profile"
    BRAND_DIRECTOR_ERA = "brand_director_era"
    COMPARISON = "comparison"
    GENERAL_TOPIC = "general_topic"


class SeasonType(StrEnum):
    SS = "SS"
    FW = "FW"
    PRE_FALL = "PRE_FALL"
    RESORT = "RESORT"
    COUTURE_SS = "COUTURE_SS"
    COUTURE_FW = "COUTURE_FW"


class Line(StrEnum):
    WOMENSWEAR_RTW = "womenswear_rtw"
    MENSWEAR = "menswear"
    COUTURE = "couture"
    PRE_COLLECTION = "pre_collection"


class SeasonRef(BaseModel):
    season_type: SeasonType
    year: int = Field(ge=1)


class ResearchTarget(BaseModel):
    brand: str | None = None
    director: str | None = None
    season_type: SeasonType | None = None
    # Set instead of season_type when the season is ambiguous ("Fall 2027").
    season_candidates: list[SeasonType] = Field(default_factory=list)
    season_year: int | None = Field(default=None, ge=1)
    line: Line | None = None
    collection_name: str | None = None
    year_from: int | None = Field(default=None, ge=1)
    year_to: int | None = Field(default=None, ge=1)
    resolved_director_ids: list[str] = Field(default_factory=list)
    resolution_outcome: ResolutionOutcome | None = None
    resolution_notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_target(self) -> "ResearchTarget":
        if self.year_from and self.year_to and self.year_from > self.year_to:
            raise ValueError("year_from must be less than or equal to year_to")
        if self.season_type and self.season_candidates:
            raise ValueError("use season_type or season_candidates, not both")
        return self


# Brief §2.4 comparison dimensions; used when a comparison names no axes.
DEFAULT_COMPARISON_AXES: tuple[str, ...] = (
    "Creative direction",
    "Design philosophy",
    "Silhouette",
    "Color palette",
    "Fabrics and textures",
    "Craftsmanship",
    "Inspirations and themes",
    "Historical context",
)


class ResearchQuery(BaseModel):
    raw_query: str
    intent: ResearchIntent
    targets: list[ResearchTarget] = Field(default_factory=list)
    topic: str | None = None
    comparison_axes: list[str] = Field(default_factory=list)
    as_of_date: date
    # Query-level season from a relative phrase ("this season"), resolved from as_of_date.
    season_context: SeasonRef | None = None
    parse_notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_targets_for_intent(self) -> "ResearchQuery":
        # D6: 0 targets = general, 1 = single, 2+ = comparison.
        count = len(self.targets)
        if self.intent == ResearchIntent.COMPARISON:
            if count < 2:
                raise ValueError("comparison needs at least two targets")
            if not self.comparison_axes:
                self.comparison_axes = list(DEFAULT_COMPARISON_AXES)
        elif self.intent == ResearchIntent.GENERAL_TOPIC:
            if count != 0:
                raise ValueError("general_topic takes no targets")
            if not self.topic:
                raise ValueError("general_topic needs a topic")
        elif count != 1:
            raise ValueError(f"{self.intent.value} needs exactly one target")
        return self
