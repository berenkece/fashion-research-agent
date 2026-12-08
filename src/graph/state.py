"""Shared LangGraph state (brief §5)."""

import operator
from datetime import date
from typing import Annotated

from pydantic import BaseModel, Field

from src.models.analysis import AnalysisResult
from src.models.collection import ImageReference
from src.models.comparison import Comparison
from src.models.query import ResearchQuery
from src.models.report import ResearchReport
from src.models.research import (
    EvidenceItem,
    RejectedResult,
    ResearchPlan,
    RetrievedResult,
    TaskCoverage,
)
from src.resolvers.entity_resolver import ResolutionResult


class ResearchState(BaseModel):
    raw_query: str
    as_of_date: date
    query: ResearchQuery | None = None
    resolutions: list[ResolutionResult] = Field(default_factory=list)  # one per target
    plan: ResearchPlan | None = None
    # Appended by every web_research round.
    search_results: Annotated[list[RetrievedResult], operator.add] = Field(default_factory=list)
    research_round: int = 0  # rounds already run
    pending_task_ids: list[str] = Field(default_factory=list)  # tasks to retry next round
    # Recomputed from all search_results by every evidence_validator pass.
    evidence: list[EvidenceItem] = Field(default_factory=list)
    rejected: list[RejectedResult] = Field(default_factory=list)
    coverage: list[TaskCoverage] = Field(default_factory=list)
    images: list[ImageReference] = Field(default_factory=list)  # verified first (M7)
    image_notes: list[str] = Field(default_factory=list)  # e.g. search disabled, no verified image
    analysis: AnalysisResult | None = None
    comparison: Comparison | None = None
    report: ResearchReport | None = None
    errors: Annotated[list[str], operator.add] = Field(default_factory=list)
