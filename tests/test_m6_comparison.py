"""M6: collection_comparison — axis queries, per-side summaries, checks, rendering.

No network. Sides are two eras of the fictional Maison Test house (`.invalid`
domains); the LLM is a fake that answers by schema.
"""

import re
from datetime import date
from pathlib import Path

import pytest

from src import cli
from src.agents.comparison import run_comparison
from src.agents.query_parser import ExtractedTarget, QueryExtraction, resolve_targets
from src.agents.report_generator import render_markdown
from src.agents.research_planner import plan_research
from src.graph.workflow import WorkflowDeps, run_research
from src.llm.client import LLMError
from src.models.analysis import (
    AnalysisDraft,
    AnalysisResult,
    ClaimDraft,
    ClaimExtraction,
)
from src.models.comparison import AxisDraft, ComparisonDraft, SideDraft
from src.models.query import (
    ResearchIntent,
    ResearchQuery,
    ResearchTarget,
)
from src.reports.registry import COMPARISON, GAPS, REFERENCES, ReportSpec
from src.resolvers.entity_resolver import EntityResolver, load_seed_file
from src.tools.web_search import SearchResult
from src.utils.source_utils import (
    BlockRules,
    SourceClassifier,
    SourceTierConfig,
    TierEntry,
)

AS_OF = date(2026, 11, 30)
FIXTURE = Path(__file__).parent / "fixtures" / "maison_test.json"
TIERS = SourceTierConfig(
    tier_1=[TierEntry(publisher="Press One", domains=["press-one.invalid"])],
    tier_2=[TierEntry(publisher="Press Two", domains=["press-two.invalid"])],
    blocked=BlockRules(platforms=["social"]),
)
FOUNDER = "Maison Test · Founder Designer"
SUCCESSOR = "Maison Test · Successor Designer"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setenv("MODEL_FAST", "test-fast-model")
    monkeypatch.setenv("MODEL_SMART", "test-smart-model")
    for name in ("LLM_TEMPERATURE", "OPENAI_API_KEY", "TAVILY_API_KEY", "SEARCH_PROVIDER", "CACHE_MODE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def resolver():
    return EntityResolver(load_seed_file(FIXTURE))


# ------------------------------------------------------------------- fakes


def target(**fields) -> ExtractedTarget:
    return ExtractedTarget(**{**dict.fromkeys(ExtractedTarget.model_fields), **fields})


def comparison_extraction(*directors, axes=()) -> QueryExtraction:
    return QueryExtraction(in_scope=True, intent="comparison", targets=[target(brand="Maison Test", director=d) for d in directors],
                           topic=None, comparison_axes=list(axes), relative_time_text=None)


def draft(text, source_ids, kind="fact") -> ClaimDraft:
    return ClaimDraft(text=text, section="Overview", kind=kind, source_ids=source_ids, designers=[], show_date=None, venue=None, collection_house=None, collection_season=None, disagreement=None, designers_own_view=False,
                      credited_designers=[], career_event=None)


def source_id(prompt: str, publisher: str) -> str:
    return re.search(r"\[(S\d+)\] " + re.escape(publisher) + " ", prompt).group(1)


def claim_id(prompt: str, text: str) -> str:
    return re.search(r"(C\d+) \([^)]*\) " + re.escape(text), prompt).group(1)


def side_claims(prompt):
    if "Founder Designer" in prompt.split("\n", 1)[0]:
        one, two = source_id(prompt, "Press One"), source_id(prompt, "Press Two")
        return [draft("The founder favoured long, narrow coats.", [one, two]),
                draft("The founder worked mostly in grey wool.", [one])]
    two = source_id(prompt, "Press Two")
    return [draft("The successor cut wide, sculptural shoulders.", [two])]


def side(label, keywords, summary, ids) -> SideDraft:
    return SideDraft(side=label, keywords=keywords, summary=summary, claim_ids=ids)


def default_comparison(prompt):
    long_coats = claim_id(prompt, "The founder favoured long")
    wool = claim_id(prompt, "The founder worked mostly")
    shoulders = claim_id(prompt, "The successor cut wide")
    return [
        AxisDraft(axis="Silhouette", sides=[
            side(FOUNDER, "long narrow coats", "Long, narrow coats defined the founder's line.", [long_coats]),
            side(SUCCESSOR, "wide sculptural shoulders", "The successor widened the shoulder.", [shoulders]),
        ], comparison="The founder kept the line narrow while the successor widened it.",
            claim_ids=[long_coats, shoulders]),
        AxisDraft(axis="fabrics and textures", sides=[  # case differs from the axis: still matched
            side(FOUNDER, "grey wool", "Grey wool was the founder's main cloth.", [wool]),
            side(SUCCESSOR, "invented", "The successor used silk.", [wool]),  # the other side's claim
        ], comparison="Both used wool.", claim_ids=[wool]),
        AxisDraft(axis="Not an axis", sides=[], comparison=None, claim_ids=[]),
    ]


class FakeLLM:
    def __init__(self, comparison=default_comparison, fail=()):
        self.comparison = comparison
        self.fail = set(fail)
        self.calls: list[dict] = []
        self.extraction = comparison_extraction("Founder Designer", "Successor Designer")

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        schema = kwargs["schema"]
        if schema.__name__ in self.fail:
            raise LLMError("model unavailable")
        if schema is QueryExtraction:
            return self.extraction
        if schema is ClaimExtraction:
            return ClaimExtraction(claims=side_claims(kwargs["user_input"]))
        if schema is AnalysisDraft:
            return AnalysisDraft(paragraphs=[])
        if schema is ComparisonDraft:
            return ComparisonDraft(axes=self.comparison(kwargs["user_input"]))
        raise AssertionError(schema)


class FakeSearch:
    name = "fake"

    def __init__(self):
        self.queries: list[str] = []

    def search(self, query, max_results=5, include_domains=None, exclude_domains=None):
        self.queries.append(query)
        if include_domains:
            return []
        who = "Founder Designer" if "Founder" in query else "Successor Designer"
        slug = who.split()[0].lower()
        return [SearchResult(title=f"{who} at Maison Test", url=f"https://press-{n}.invalid/{slug}",
                             content=f"{who} at Maison Test, a profile.", provider="fake") for n in ("one", "two")]


def run(resolver, llm, raw="Founder vs Successor at Maison Test"):
    deps = WorkflowDeps(llm=llm, search=FakeSearch(), resolver=resolver,
                        classifier=SourceClassifier(TIERS, brands=resolver.seed.brands))
    return run_research(raw, as_of=AS_OF, deps=deps)


# ----------------------------------------------------------------- planner


def comparison_query(resolver, *directors, axes=()) -> ResearchQuery:
    targets = [ResearchTarget(brand="Maison Test", director=d) for d in directors]
    query = ResearchQuery(raw_query="q", intent=ResearchIntent.COMPARISON, targets=targets, as_of_date=AS_OF,
                          comparison_axes=list(axes))
    resolve_targets(query, resolver)
    return query


def test_each_side_gets_grouped_axis_queries(resolver):
    query = comparison_query(resolver, "Founder Designer", "Successor Designer")
    plan = plan_research(query, resolve_targets(query, resolver), resolver)
    first = plan.tasks[0].query_rounds[0]
    assert "Founder Designer Maison Test creative direction design philosophy silhouette" in first
    assert "Founder Designer Maison Test colour palette fabrics craftsmanship" in first
    assert "Founder Designer Maison Test inspirations history" in first
    axis_queries = [q for q in plan.tasks[1].query_rounds[0] if q.endswith(("silhouette", "craftsmanship", "history"))]
    assert axis_queries == [
        "Successor Designer Maison Test creative direction design philosophy silhouette",
        "Successor Designer Maison Test colour palette fabrics craftsmanship",
        "Successor Designer Maison Test inspirations history",
    ]


def test_user_axes_give_one_query_per_three_axes(resolver):
    query = comparison_query(resolver, "Founder Designer", "Successor Designer", axes=["silhouettes"])
    plan = plan_research(query, resolve_targets(query, resolver), resolver)
    assert [q for q in plan.tasks[0].query_rounds[0] if q.endswith("silhouettes")] == [
        "Founder Designer Maison Test silhouettes"
    ]


def test_non_comparison_plans_have_no_axis_queries(resolver):
    query = ResearchQuery(raw_query="q", intent=ResearchIntent.BRAND_DIRECTOR_ERA, as_of_date=AS_OF,
                          targets=[ResearchTarget(brand="Maison Test", director="Founder Designer")])
    plan = plan_research(query, resolve_targets(query, resolver), resolver)
    assert not any("silhouette" in q for r in plan.tasks[0].query_rounds for q in r)


# --------------------------------------------------------- end to end (graph)


def test_comparison_report(resolver):
    llm = FakeLLM()
    state = run(resolver, llm)
    assert state.errors == []
    comparison = state.report.comparison
    assert comparison.sides == [FOUNDER, SUCCESSOR]
    # Only themes with material on both sides: no empty cell that reads as a judgement (user, 2026-12-08).
    assert [axis.axis for axis in comparison.axes] == ["Silhouette"]
    silhouette = comparison.axes[0]
    assert [c.keywords for c in silhouette.cells] == ["long narrow coats", "wide sculptural shoulders"]
    assert all(c.summary.origin == "ai" and c.summary.source_ids for c in silhouette.cells)
    assert silhouette.comparison.text.startswith("The founder kept the line narrow")

    # Fabrics: the successor's summary cited the founder's claim, so it is dropped, never filled in.
    assert any("cited claims of another side" in d for d in comparison.dropped)

    gaps = state.report.gaps_and_conflicts
    left_out = next(g for g in gaps if g.startswith("Comparison — left out"))
    assert "Creative direction" in left_out and "Fabrics and textures" in left_out
    assert FOUNDER not in left_out and SUCCESSOR not in left_out  # names no side

    comparison_call = next(c for c in llm.calls if c["schema"] is ComparisonDraft)
    assert comparison_call["model"] == "test-smart-model"
    assert f"Claims for side “{FOUNDER}”" in comparison_call["user_input"]

    text = render_markdown(state.report)
    assert f"| Axis | {FOUNDER} | {SUCCESSOR} |" in text
    assert "| Silhouette | long narrow coats [" in text
    assert "| Fabrics and textures |" not in text and "| — |" not in text and "no evidence found" not in text
    assert "### Silhouette" in text and "### Craftsmanship" not in text
    assert "*Comparison (AI interpretation):* The founder kept the line narrow" in text
    assert text.index("## Comparison") < text.index(f"## {GAPS}") < text.index(f"## {REFERENCES}")


def test_comparison_failure_still_gives_a_report(resolver):
    state = run(resolver, FakeLLM(fail={"ComparisonDraft"}))
    assert state.errors == ["collection_comparison: model unavailable"]
    assert state.report.comparison.axes == []
    assert "No comparison: the comparison step failed (see Errors)." in state.report.gaps_and_conflicts
    assert "## Comparison" in render_markdown(state.report)


def test_three_sides(resolver):
    def two_of_three(prompt):
        return default_comparison(prompt)  # nothing for the third side

    llm = FakeLLM(comparison=two_of_three)
    llm.extraction = comparison_extraction("Founder Designer", "Successor Designer", "Third Designer")
    state = run(resolver, llm)
    assert len(state.report.comparison.sides) == 3
    assert state.report.comparison.axes == []  # a theme needs every side
    assert "No comparison: no theme has sourced material on every side." in state.report.gaps_and_conflicts


def test_non_comparison_queries_never_compare(resolver):
    llm = FakeLLM()
    llm.extraction = QueryExtraction(in_scope=True, intent="brand_director_era",
                                     targets=[target(brand="Maison Test", director="Founder Designer")],
                                     topic=None, comparison_axes=[], relative_time_text=None)
    state = run(resolver, llm, raw="Founder Designer at Maison Test")
    assert state.comparison is None and state.report.comparison is None
    assert not any(c["schema"] is ComparisonDraft for c in llm.calls)
    assert "## Comparison" not in render_markdown(state.report)


# ---------------------------------------------------------- checks in isolation


def test_no_sourced_claims_means_no_llm_call(resolver):
    query = comparison_query(resolver, "Founder Designer", "Successor Designer")
    llm = FakeLLM()
    result, errors = run_comparison(query, AnalysisResult(), {}, llm, "m", 0)
    assert llm.calls == [] and errors == []
    assert result.gaps == ["No comparison: there are no sourced claims for any side."]
    assert result.axes == []


def test_content_rules_apply_to_summaries(resolver):
    def comparison(prompt):
        coats = claim_id(prompt, "The founder favoured long")
        return [AxisDraft(axis="Silhouette", sides=[
            side(FOUNDER, "coats", "The founder was arrested once.", [coats])], comparison=None, claim_ids=[])]

    state = run(resolver, FakeLLM(comparison=comparison))
    assert state.report.comparison.axes == []
    assert any("content rule (D11)" in d for d in state.report.comparison.dropped)


def test_spec_requires_comparison_section_with_flag():
    with pytest.raises(ValueError, match="Comparison section"):
        ReportSpec(intent=ResearchIntent.COMPARISON, sections=["Overview", GAPS, REFERENCES], includes_comparison=True,
                   research_tasks=[], section_guides={"Overview": "x"})
    with pytest.raises(ValueError, match="Comparison section"):
        ReportSpec(intent=ResearchIntent.COLLECTION, sections=["Overview", COMPARISON, GAPS, REFERENCES],
                   research_tasks=[], section_guides={"Overview": "x"})


def test_comparison_module_has_no_house_names():
    from src.agents import comparison

    text = Path(comparison.__file__).read_text(encoding="utf-8").casefold()
    for name in ("dior", "loewe", "galliano", "anderson", "chanel"):
        assert name not in text


def test_trace_shows_comparison_summary(resolver, monkeypatch, capsys):
    state = run(resolver, FakeLLM())
    monkeypatch.setattr(cli, "run_research", lambda raw, as_of=None: state)
    cli.main(["x", "--trace"])
    assert "Comparison: 1 axes × 2 sides, 2/2 cells with evidence, 1 dropped" in capsys.readouterr().out
