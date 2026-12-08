"""Report types (D6, D11). Adding a report type = adding one ReportSpec here.

The analysis and report nodes read everything from the spec: which sections
exist, what each one is for (the guide the claim extractor sees), where seed
tenure facts go, and which sections get an "Analysis (AI interpretation)".
"""

from pydantic import BaseModel, Field, model_validator

from src.models.query import ResearchIntent

GAPS = "Gaps & Conflicts"
REFERENCES = "References"
VISUAL = "Visual Research"
COMPARISON = "Comparison"
# Built by the report generator itself, not filled with claims.
GENERATED_SECTIONS = (VISUAL, COMPARISON, GAPS, REFERENCES)


class ReportSpec(BaseModel):
    intent: ResearchIntent
    sections: list[str]
    includes_comparison: bool = False
    research_tasks: list[str]
    # What each content section holds; given to the claim extractor so it can file claims.
    section_guides: dict[str, str] = Field(default_factory=dict)
    overview_section: str | None = None  # identity facts (brand, season, designer)
    tenure_section: str | None = None  # seed tenure facts (D4)
    analysis_sections: list[str] = Field(default_factory=list)  # get AI interpretation paragraphs
    # Most web claims a section shows (per group); short sections for what the header already draws.
    section_limits: dict[str, int] = Field(default_factory=dict)
    # Split every content section by tenure (periods, D6) or by target (comparison).
    split_by: str | None = None  # "tenure" | "target" | None

    @model_validator(mode="after")
    def check_sections(self) -> "ReportSpec":
        if GAPS not in self.sections or REFERENCES not in self.sections:
            raise ValueError("every report has Gaps & Conflicts and References (D11)")
        if self.includes_comparison != (COMPARISON in self.sections):
            raise ValueError("a Comparison section exactly when includes_comparison (D11)")
        content = set(self.content_sections())
        for name in [self.overview_section, self.tenure_section, *self.analysis_sections, *self.section_guides,
                     *self.section_limits]:
            if name is not None and name not in content:
                raise ValueError(f"{self.intent.value}: {name!r} is not a content section")
        if set(self.section_guides) != content:
            raise ValueError(f"{self.intent.value}: every content section needs a guide")
        if VISUAL not in self.sections:
            raise ValueError("every report has a Visual Research section (M7)")
        return self

    def content_sections(self) -> list[str]:
        return [name for name in self.sections if name not in GENERATED_SECTIONS]


CAREER = "Career in brief"
PERSPECTIVES = "Perspectives"
_PERSPECTIVES_GUIDE = (
    "How critics, editors and the industry read the work and its place in fashion: assessments, debates, "
    "comparisons with peers; each view attributed to its source."
)
INSPIRATIONS = "Inspirations & point of view"
_INSPIRATIONS_GUIDE = (
    "What the work draws on (art, craft, history, film, people, places, objects) and the ideas about clothes, "
    "the body and fashion behind it; name the collection or piece where it shows."
)
_PERIOD_GUIDES = {
    "Period overview": "What the house stood for in fashion in the period and what changed. No appointments or dates.",
    INSPIRATIONS: _INSPIRATIONS_GUIDE,
    "Design language of the period": "Silhouettes, materials, techniques, colours, recurring motifs and references.",
    "Key collections": "Named collections or shows (season and year) and what made them notable.",
    PERSPECTIVES: _PERSPECTIVES_GUIDE,
    "Industry context": "Market, ownership, competitors and wider fashion context of the period.",
    "Who led the house": "Creative directors in the period with dates: one short statement each.",
}

# M7: every report type has a Visual Research section, right after its overview.
_PERIOD_SECTIONS = [next(iter(_PERIOD_GUIDES)), VISUAL, *list(_PERIOD_GUIDES)[1:]]

REPORT_SPECS: dict[ResearchIntent, ReportSpec] = {
    ResearchIntent.COLLECTION: ReportSpec(
        intent=ResearchIntent.COLLECTION,
        sections=[
            "Collection Overview", "Historical Context", "Creative Direction",
            "Design Language", VISUAL, "Critical Analysis", GAPS, REFERENCES,
        ],
        research_tasks=["collection", "tenures", "sources", "images"],
        section_guides={
            "Collection Overview": "Show date, venue, number of looks, collection name, status (shown/announced).",
            "Historical Context": "The house and the designer's tenure at the time; industry context of the season.",
            "Creative Direction": "Stated inspirations, themes, concepts and design philosophy behind the collection.",
            "Design Language": "Silhouettes, fabrics, colours, textures, patterns and craftsmanship seen in the collection.",
            "Critical Analysis": "Critics' assessments, reception and significance of the collection.",
        },
        overview_section="Collection Overview",
        tenure_section="Historical Context",
        analysis_sections=["Critical Analysis"],
    ),
    ResearchIntent.PERSON_PROFILE: ReportSpec(
        intent=ResearchIntent.PERSON_PROFILE,
        # The work first (user, 2026-12-04 and 2026-12-08): what inspires it, what was made, how it is
        # read. The career is one short section; its dates are in the header's timeline.
        sections=["Overview", VISUAL, INSPIRATIONS, "Design signature", "Key collections", PERSPECTIVES,
                  "Influence & legacy", CAREER, GAPS, REFERENCES],
        research_tasks=["person", "tenures", "sources"],
        section_guides={
            "Overview": "What the designer brings to fashion and what the work is known for. No appointments, dates "
                        "or education.",
            INSPIRATIONS: _INSPIRATIONS_GUIDE,
            "Design signature": "Recurring silhouettes, materials, techniques, motifs and references that define the work.",
            "Key collections": "Named collections or shows (house, season, year) and what made them notable.",
            PERSPECTIVES: _PERSPECTIVES_GUIDE,
            "Influence & legacy": "What the work changed in fashion and at the houses they led; awards.",
            CAREER: "At most three short statements: training, own label, and houses worked for, with dates.",
        },
        overview_section="Overview",
        tenure_section=CAREER,
        analysis_sections=[INSPIRATIONS, "Design signature", PERSPECTIVES, "Influence & legacy"],
        section_limits={CAREER: 3},
    ),
    ResearchIntent.BRAND_PERIOD: ReportSpec(
        intent=ResearchIntent.BRAND_PERIOD,
        sections=[*_PERIOD_SECTIONS, GAPS, REFERENCES],
        research_tasks=["brand_period", "tenures", "sources", "images"],
        section_guides=_PERIOD_GUIDES,
        overview_section="Period overview",
        tenure_section="Who led the house",
        analysis_sections=[INSPIRATIONS, "Design language of the period", PERSPECTIVES],
        section_limits={"Who led the house": 1},
        split_by="tenure",
    ),
    ResearchIntent.BRAND_DIRECTOR_ERA: ReportSpec(
        intent=ResearchIntent.BRAND_DIRECTOR_ERA,
        sections=[*_PERIOD_SECTIONS, GAPS, REFERENCES],
        research_tasks=["brand_director_era", "tenures", "sources", "images"],
        section_guides=_PERIOD_GUIDES,
        overview_section="Period overview",
        tenure_section="Who led the house",
        analysis_sections=[INSPIRATIONS, "Design language of the period", PERSPECTIVES],
        section_limits={"Who led the house": 1},
        split_by="tenure",
    ),
    ResearchIntent.BRAND_OVERVIEW: ReportSpec(
        intent=ResearchIntent.BRAND_OVERVIEW,
        sections=["Founding & history", VISUAL, "House codes", "Current direction", PERSPECTIVES,
                  "Creative-director timeline", GAPS, REFERENCES],
        research_tasks=["brand", "tenures", "sources"],
        section_guides={
            "Founding & history": "Founding, founder and the moments that defined the house in fashion.",
            "House codes": "Signature silhouettes, motifs, materials and emblematic pieces, and where they come from.",
            "Current direction": "The current creative director's reading of the house: named recent collections.",
            PERSPECTIVES: _PERSPECTIVES_GUIDE,
            "Creative-director timeline": "Creative directors over time, with dates.",
        },
        overview_section="Founding & history",
        tenure_section="Creative-director timeline",
        analysis_sections=["House codes", PERSPECTIVES],
    ),
    ResearchIntent.GENERAL_TOPIC: ReportSpec(
        intent=ResearchIntent.GENERAL_TOPIC,
        sections=["Summary", VISUAL, "Key themes", "Examples", GAPS, REFERENCES],
        research_tasks=["general_topic", "sources"],
        section_guides={
            "Summary": "The main points of the topic in the requested period.",
            "Key themes": "Distinct trends or themes, each with the evidence for it.",
            "Examples": "Specific collections, houses or products that illustrate the themes.",
        },
        overview_section="Summary",
        analysis_sections=["Key themes"],
    ),
    ResearchIntent.COMPARISON: ReportSpec(
        intent=ResearchIntent.COMPARISON,
        sections=["Overview", VISUAL, COMPARISON, GAPS, REFERENCES],
        includes_comparison=True,
        research_tasks=["targets", "sources", "images", "comparison"],
        section_guides={"Overview": "Each side's approach to fashion: ideas, inspirations, silhouettes, materials, colours, "
                                    "craft and named collections. No appointments, exits or job titles."},
        overview_section="Overview",
        tenure_section="Overview",
        split_by="target",
    ),
}


def get_report_spec(intent: ResearchIntent) -> ReportSpec:
    return REPORT_SPECS[intent]
