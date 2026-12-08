"""collection_comparison (D7, M6) types: what MODEL_SMART fills in, and the checked result.

LLM schemas have no defaults (strict structured outputs), like the parser's (M3).
"""

from pydantic import BaseModel, Field

from src.models.collection import Claim

# ------------------------------------------------------------------- LLM schema


class SideDraft(BaseModel):
    side: str = Field(description="The side's label, exactly as listed.")
    keywords: str | None = Field(description="3-8 words for the summary table; null when this side has no claims.")
    summary: str | None = Field(
        description="1-2 sentences on this axis for this side, from this side's claims only; null when it has none."
    )
    claim_ids: list[str] = Field(description="This side's claims the summary rests on, e.g. ['C3'].")


class AxisDraft(BaseModel):
    axis: str = Field(description="The axis, exactly as listed.")
    sides: list[SideDraft]
    comparison: str | None = Field(
        description="2-3 sentences comparing the sides on this axis; null unless at least two sides have claims."
    )
    claim_ids: list[str] = Field(description="Claims the comparison rests on, from any side.")


class ComparisonDraft(BaseModel):
    axes: list[AxisDraft]


# ----------------------------------------------------------------- node output


class ComparisonCell(BaseModel):
    side: str
    keywords: str | None = None  # table cell
    summary: Claim | None = None  # AI summary of this side's cited claims; None = no evidence


class ComparisonAxis(BaseModel):
    axis: str
    cells: list[ComparisonCell] = Field(default_factory=list)  # one per side, in side order
    comparison: Claim | None = None  # "Comparison (AI interpretation)"


class Comparison(BaseModel):
    sides: list[str] = Field(default_factory=list)
    axes: list[ComparisonAxis] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)  # axes without evidence, per side
    dropped: list[str] = Field(default_factory=list)  # trace only
