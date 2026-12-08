"""fashion_analysis (M5) types: what the LLM fills in, and what the node returns.

LLM schemas have no defaults (required-but-nullable fields) so they stay valid
for strict structured outputs, like the parser's schema (M3).
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from src.models.collection import Claim, Source

# ------------------------------------------------------- claim extraction (MODEL_FAST)


class CareerEventDraft(BaseModel):
    person: str = Field(description="The designer, as named in the source.")
    house: str | None = Field(description="The house or label, as named in the source.")
    event: Literal["appointed", "dismissed", "left"] = Field(
        description="appointed; dismissed (the house ended it); left (by choice or mutual agreement)."
    )
    date: str | None = Field(description="Date of the event as YYYY-MM-DD, YYYY-MM or YYYY; null if not stated.")


class DisagreementDraft(BaseModel):
    source_ids: list[str] = Field(description="The listed sources that say something different, e.g. ['S7'].")
    value: str = Field(description="What they say instead, only the date, number or name as written there, e.g. '1975'.")


class ClaimDraft(BaseModel):
    text: str = Field(description="One statement, paraphrased in your own words, one sentence.")
    section: str = Field(description="The report section it belongs to, exactly as listed.")
    kind: Literal["fact", "opinion"] = Field(
        description="fact: checkable (dates, places, names, what was shown). "
        "opinion: a judgement or framing by the source (critic's view, the house's own description)."
    )
    designers_own_view: bool = Field(
        description="True only if the statement reports what the designer personally said or thinks about their work "
        "(an interview, a stated inspiration). False for critics, editors and the house."
    )
    source_ids: list[str] = Field(description="Every listed source that states this, e.g. ['S1', 'S4'].")
    designers: list[str] = Field(description="Designers this statement is about, as named; empty if none.")
    show_date: str | None = Field(
        description="Only if the statement gives the date the target collection was shown: YYYY-MM-DD. Else null."
    )
    venue: str | None = Field(
        description="Only if the statement says where the target collection was shown, e.g. 'Musée Rodin, Paris'. "
        "Else null."
    )
    credited_designers: list[str] = Field(
        description="Only if the statement says who designed the target collection: their names. Else empty."
    )
    collection_house: str | None = Field(
        description="If the statement is about one specific collection or show: its house, e.g. 'Dior'. Else null."
    )
    collection_season: str | None = Field(
        description="That collection's season with its year as written, e.g. 'Fall 2007 Couture', 'Spring 2016'. "
        "Else null."
    )
    career_event: CareerEventDraft | None = Field(
        description="Only if the statement reports an appointment or an exit with a house. Else null."
    )
    disagreement: DisagreementDraft | None = Field(
        description="Only if other listed sources give a different date, number or name for this same fact. Else null."
    )


class ClaimExtraction(BaseModel):
    claims: list[ClaimDraft]


# ------------------------------------------------------- interpretation (MODEL_SMART)


class InterpretationDraft(BaseModel):
    section: str = Field(description="One of the analysis sections, exactly as listed.")
    group: str | None = Field(description="A group label exactly as listed, or null for the whole section.")
    text: str = Field(description="2-4 sentences of interpretation, based only on the listed claims.")
    claim_ids: list[str] = Field(description="The claims this interpretation rests on, e.g. ['C2', 'C5'].")


class AnalysisDraft(BaseModel):
    paragraphs: list[InterpretationDraft]


# ------------------------------------------------------------------ node output


class CareerEvent(BaseModel):
    person: str
    house: str | None = None
    event: Literal["appointed", "dismissed", "left"]
    when: date | None = None  # a partial date is taken at its start


class SectionedClaim(BaseModel):
    claim_id: str
    section: str
    group: str | None = None  # tenure label (periods) or target label (comparison)
    task_id: str | None = None
    designers: list[str] = Field(default_factory=list)
    claim: Claim
    # Structured details the report header uses (M7.5): only what the claim itself states.
    show_date: date | None = None
    venue: str | None = None
    career_event: CareerEvent | None = None
    # The specific collection the claim is about, as written (drives the design images, M10).
    collection_house: str | None = None
    collection_season: str | None = None


class AnalysisResult(BaseModel):
    claims: list[SectionedClaim] = Field(default_factory=list)  # sourced facts/opinions + seed facts
    interpretations: list[SectionedClaim] = Field(default_factory=list)  # Analysis (AI interpretation)
    seed_sources: list[Source] = Field(default_factory=list)  # seed rows cited by seed facts
    gaps: list[str] = Field(default_factory=list)  # conflicts, seed freshness, uneven evidence
    notices: list[str] = Field(default_factory=list)  # e.g. announced collection (D1)
    dropped: list[str] = Field(default_factory=list)  # why claims were dropped; trace only, not in the report
