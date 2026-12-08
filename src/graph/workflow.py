"""LangGraph workflow (D7): query_parser → entity_resolver → research_planner →
web_research → evidence_validator (→ web_research retry) → fashion_analysis →
image_research → report_generator, with collection_comparison in between for
comparison queries. image_research runs once, after the analysis, so it can search
the collections the report's sources name (design images, 2026-12-04).

Nodes never raise: errors go to `state.errors` and the run continues. Once the
query is parsed, a report is always produced, even without search or LLM.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from functools import wraps
from typing import Any

from langgraph.graph import END, START, StateGraph

from src.agents.comparison import run_comparison
from src.agents.fashion_analyst import Models, run_analysis
from src.agents.images import collection_steps, run_image_research
from src.agents.query_parser import parse_query, resolve_targets
from src.agents.report_generator import build_report
from src.agents.research_planner import plan_research
from src.agents.researcher import run_searches
from src.agents.validator import validate_evidence
from src.config import (
    ConfigError,
    cache_mode,
    llm_temperature,
    model_name,
    search_provider_name,
)
from src.graph.state import ResearchState
from src.llm.client import OpenAIStructuredLLM, StructuredLLM
from src.models.analysis import AnalysisResult
from src.models.query import ResearchIntent, ResearchQuery
from src.resolvers.entity_resolver import EntityResolver
from src.tools.cache import (
    Cache,
    CachedImageProvider,
    CachedSearchProvider,
    CachedStructuredLLM,
)
from src.tools.image_search import ImageSearchProvider, make_image_provider
from src.tools.web_search import SearchProvider, make_search_provider
from src.utils.source_utils import SourceClassifier

MAX_RETRIES = 2  # D7: evidence_validator → web_research while retries < 2
_APPEND_FIELDS = {"search_results", "errors"}  # operator.add reducers in ResearchState


@dataclass
class WorkflowDeps:
    llm: StructuredLLM
    search: SearchProvider | None
    resolver: EntityResolver
    classifier: SourceClassifier
    search_unavailable: str | None = None  # why search is None
    images: ImageSearchProvider | None = None
    images_unavailable: str | None = "image search is not configured"  # why images is None (D2)


def default_deps(mode: str | None = None) -> WorkflowDeps:
    """Real dependencies from env. Raises ConfigError only for an invalid CACHE_MODE;
    a missing search key just disables search (reported in state.errors).
    `mode` overrides CACHE_MODE (the app's "cache only" vs "live" switch)."""
    cache = Cache(mode=mode or cache_mode())
    resolver = EntityResolver()
    llm = CachedStructuredLLM(OpenAIStructuredLLM(), cache)
    search: SearchProvider | None
    unavailable = None
    try:
        search = CachedSearchProvider(make_search_provider(), cache, search_provider_name())
    except ConfigError as exc:
        if cache.mode == "read_only":
            # Demo mode serves cached searches and needs no key.
            search = CachedSearchProvider(None, cache, search_provider_name())
        else:
            search, unavailable = None, str(exc)
    images: ImageSearchProvider | None
    images_unavailable = None
    try:
        images = CachedImageProvider(make_image_provider(), cache, "serper")
    except ConfigError as exc:
        if cache.mode == "read_only":
            images = CachedImageProvider(None, cache, "serper")
        else:
            images, images_unavailable = None, str(exc)
    return WorkflowDeps(llm=llm, search=search, resolver=resolver,
                        classifier=SourceClassifier(brands=resolver.seed.brands), search_unavailable=unavailable,
                        images=images, images_unavailable=images_unavailable)


def _safe(name: str) -> Callable:
    def decorate(node: Callable[[Any, ResearchState], dict]) -> Callable:
        @wraps(node)
        def run(self, state: ResearchState) -> dict:
            try:
                return node(self, state)
            except Exception as exc:  # noqa: BLE001 - a node never crashes the graph (D7)
                return {"errors": [f"{name}: unexpected error: {type(exc).__name__}: {exc}"]}

        return run

    return decorate


class Nodes:
    def __init__(self, deps: WorkflowDeps) -> None:
        self.deps = deps

    @_safe("query_parser")
    def query_parser(self, state: ResearchState) -> dict:
        if state.query is not None:
            return {}  # already structured (M8 guided form): no LLM call
        parsed = parse_query(
            state.raw_query, as_of=state.as_of_date, llm=self.deps.llm, resolver=self.deps.resolver, resolve=False
        )
        return {"query": parsed.query, "errors": parsed.errors}

    @_safe("entity_resolver")
    def entity_resolver(self, state: ResearchState) -> dict:
        query = state.query.model_copy(deep=True)
        resolutions = resolve_targets(query, self.deps.resolver)
        return {"query": query, "resolutions": resolutions}

    @_safe("research_planner")
    def research_planner(self, state: ResearchState) -> dict:
        plan = plan_research(state.query, state.resolutions, self.deps.resolver)
        errors = [] if plan.tasks else ["research_planner: nothing to search for this query"]
        return {"plan": plan, "errors": errors}

    @_safe("web_research")
    def web_research(self, state: ResearchState) -> dict:
        round_index = state.research_round
        if self.deps.search is None:
            reason = self.deps.search_unavailable or "no search provider configured"
            return {"research_round": round_index + 1, "errors": [f"web_research: search unavailable: {reason}"]}
        task_ids = state.pending_task_ids if round_index > 0 else None
        # Blocked platforms never take result slots; retries search tier-1/2 sites only,
        # since only those can make an insufficient task sufficient.
        classifier = self.deps.classifier
        include = classifier.strong_domains() if round_index > 0 else None
        results, errors = run_searches(
            state.plan, self.deps.search, round_index, task_ids,
            include_domains=include, exclude_domains=classifier.search_exclude_domains(),
            press_domains=classifier.press_domains(),
        )
        return {"search_results": results, "research_round": round_index + 1, "errors": errors}

    @_safe("evidence_validator")
    def evidence_validator(self, state: ResearchState) -> dict:
        outcome = validate_evidence(state.plan, state.search_results, self.deps.classifier)
        rounds = {task.task_id: len(task.query_rounds) for task in state.plan.tasks}
        pending = [
            item.task_id
            for item in outcome.coverage
            if not item.sufficient and rounds.get(item.task_id, 0) > state.research_round
        ]
        return {
            "evidence": outcome.evidence,
            "rejected": outcome.rejected,
            "coverage": outcome.coverage,
            "pending_task_ids": pending,
        }

    @_safe("image_research")
    def image_research(self, state: ResearchState) -> dict:
        if self.deps.images is None:
            # D2: no key -> image search is disabled and the report says so; not an error.
            return {"image_notes": [f"Image search is disabled: {self.deps.images_unavailable}."]}
        named = collection_steps(state.analysis, state.query, self.deps.resolver) if state.query else {}
        images, notes, errors = run_image_research(state.plan, self.deps.images, self.deps.classifier, named)
        return {"images": images, "image_notes": notes, "errors": errors}

    @_safe("fashion_analysis")
    def fashion_analysis(self, state: ResearchState) -> dict:
        models, errors = _models()
        analysis, analysis_errors = run_analysis(
            state.query, state.resolutions, state.plan, state.evidence,
            self.deps.resolver, self.deps.classifier, self.deps.llm, models,
        )
        return {"analysis": analysis, "errors": errors + analysis_errors}

    @_safe("collection_comparison")
    def collection_comparison(self, state: ResearchState) -> dict:
        models, errors = _models()
        analysis = state.analysis or AnalysisResult()
        sources = {item.source.source_id: item.source for item in state.evidence}
        sources.update({source.source_id: source for source in analysis.seed_sources})
        comparison, comparison_errors = run_comparison(
            state.query, analysis, sources, self.deps.llm, models.smart, models.temperature
        )
        return {"comparison": comparison, "errors": errors + comparison_errors}

    @_safe("report_generator")
    def report_generator(self, state: ResearchState) -> dict:
        analysis = state.analysis or AnalysisResult()
        report = build_report(state.query, analysis, state.evidence, state.plan, state.coverage, state.errors,
                              comparison=state.comparison, images=state.images, image_notes=state.image_notes,
                              resolutions=state.resolutions,
                              brand_names={i: b.name for i, b in self.deps.resolver.brands.items()})
        return {"report": report}

    # -------------------------------------------------------------- routing

    @staticmethod
    def after_parser(state: ResearchState) -> str:
        return "entity_resolver" if state.query is not None else END

    @staticmethod
    def after_planner(state: ResearchState) -> str:
        # Nothing to search: still report what the seed knows.
        return "web_research" if state.plan is not None and state.plan.tasks else "fashion_analysis"

    def after_validator(self, state: ResearchState) -> str:
        retries_done = state.research_round - 1
        if self.deps.search is not None and state.pending_task_ids and retries_done < MAX_RETRIES:
            return "web_research"
        return "fashion_analysis"

    @staticmethod
    def after_images(state: ResearchState) -> str:
        # D7: the comparison step runs only when the user asked for a comparison.
        is_comparison = state.query is not None and state.query.intent == ResearchIntent.COMPARISON
        return "collection_comparison" if is_comparison else "report_generator"


def build_graph(deps: WorkflowDeps):
    nodes = Nodes(deps)
    graph = StateGraph(ResearchState)
    graph.add_node("query_parser", nodes.query_parser)
    graph.add_node("entity_resolver", nodes.entity_resolver)
    graph.add_node("research_planner", nodes.research_planner)
    graph.add_node("web_research", nodes.web_research)
    graph.add_node("evidence_validator", nodes.evidence_validator)
    graph.add_node("image_research", nodes.image_research)
    graph.add_node("fashion_analysis", nodes.fashion_analysis)
    graph.add_node("collection_comparison", nodes.collection_comparison)
    graph.add_node("report_generator", nodes.report_generator)

    graph.add_edge(START, "query_parser")
    graph.add_conditional_edges("query_parser", nodes.after_parser, ["entity_resolver", END])
    graph.add_edge("entity_resolver", "research_planner")
    graph.add_conditional_edges("research_planner", nodes.after_planner, ["web_research", "fashion_analysis"])
    graph.add_edge("web_research", "evidence_validator")
    graph.add_conditional_edges("evidence_validator", nodes.after_validator, ["web_research", "fashion_analysis"])
    graph.add_edge("fashion_analysis", "image_research")
    graph.add_conditional_edges("image_research", nodes.after_images, ["collection_comparison", "report_generator"])
    graph.add_edge("collection_comparison", "report_generator")
    graph.add_edge("report_generator", END)
    return graph.compile()


def _models() -> tuple[Models, list[str]]:
    """MODEL_FAST / MODEL_SMART from env (D3). A missing one disables that LLM step;
    the analysis reports it only if the step was needed."""
    errors: list[str] = []
    names: dict[str, str | None] = {}
    for kind in ("fast", "smart"):
        try:
            names[kind] = model_name(kind)  # type: ignore[arg-type]
        except ConfigError:
            names[kind] = None
    try:
        temperature = llm_temperature()
    except ConfigError as exc:
        temperature = None
        errors.append(f"fashion_analysis: {exc}")
    return Models(fast=names["fast"], smart=names["smart"], temperature=temperature), errors


def run_research(
    raw_query: str, *, as_of: date | None = None, deps: WorkflowDeps | None = None, query: ResearchQuery | None = None
) -> ResearchState:
    """Run the graph once. Never raises for node failures; see `errors`. A structured
    `query` (guided form) skips the LLM parser."""
    final = None
    for _, _, state in stream_research(raw_query, as_of=as_of, deps=deps, query=query):
        final = state
    return final


def stream_research(
    raw_query: str, *, as_of: date | None = None, deps: WorkflowDeps | None = None, query: ResearchQuery | None = None
):
    """Run the graph and yield (node, update, state so far) after every node, for live progress (M8)."""
    graph = build_graph(deps or default_deps())
    initial = ResearchState(raw_query=raw_query, as_of_date=as_of or (query.as_of_date if query else date.today()),
                            query=query)
    state = initial.model_dump()
    for update in graph.stream(initial, stream_mode="updates"):
        for node, changes in update.items():
            changes = changes or {}
            for key, value in changes.items():
                state[key] = (state.get(key) or []) + value if key in _APPEND_FIELDS else value
            yield node, changes, ResearchState.model_validate(state)
