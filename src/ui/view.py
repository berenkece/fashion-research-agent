"""Presentation helpers for the Streamlit app (M8): progress labels, step summaries,
key status. Pure functions, so they are tested without Streamlit."""

import os

from src.graph.state import ResearchState
from src.reports.header import INTENT_LABEL

STEP_LABELS = {
    "query_parser": "Understanding the question",
    "entity_resolver": "Finding the designers in the tenure data",
    "research_planner": "Planning the searches",
    "web_research": "Searching the web",
    "evidence_validator": "Checking the sources",
    "image_research": "Looking for verified images",
    "fashion_analysis": "Reading the sources and writing the analysis",
    "collection_comparison": "Comparing the sides",
    "report_generator": "Building the report",
}
KEYS = {"OpenAI": "OPENAI_API_KEY", "Tavily (search)": "TAVILY_API_KEY", "Serper (images)": "SERPER_API_KEY"}
CACHE_MISS = "not in cache (CACHE_MODE=read_only)"


def key_status() -> dict[str, bool]:
    """Which API keys are set. Values are never read out or shown."""
    return {label: bool(os.environ.get(variable, "").strip()) for label, variable in KEYS.items()}


def step_summary(node: str, state: ResearchState) -> str:
    """One line on what a finished step produced."""
    if node == "query_parser":
        if state.query is None:
            return "could not read the question"
        return INTENT_LABEL[state.query.intent].lower()
    if node == "entity_resolver":
        names = []
        for resolution in state.resolutions:
            for span in resolution.tenures:
                names += [n for n in span.director_names if n not in names]
        outcomes = {r.outcome for r in state.resolutions}
        found = ", ".join(names[:4]) + ("…" if len(names) > 4 else "") if names else "no designer in the tenure data"
        return found if outcomes <= {"resolved"} else f"{found} ({', '.join(sorted(outcomes))})"
    if node == "research_planner":
        tasks = state.plan.tasks if state.plan else []
        queries = sum(len(t.query_rounds[0]) + len(t.site_searches) for t in tasks)
        return f"{len(tasks)} task(s), {queries} first-round searches"
    if node == "web_research":
        return f"round {state.research_round}: {len(state.search_results)} results so far"
    if node == "evidence_validator":
        counted = sum(1 for e in state.evidence if "counted" in e.status_by_task.values())
        enough = all(c.sufficient for c in state.coverage) if state.coverage else False
        verdict = "enough independent sources" if enough else "not enough yet"
        return f"{counted} counted, {len(state.evidence) - counted} context, {len(state.rejected)} rejected — {verdict}"
    if node == "image_research":
        verified = sum(1 for i in state.images if i.verification_status == "verified")
        return f"{verified} verified image(s)" if state.images or not state.image_notes else state.image_notes[0]
    if node == "fashion_analysis" and state.analysis is not None:
        web = sum(1 for c in state.analysis.claims if c.claim.origin == "web")
        return f"{web} sourced claim(s), {len(state.analysis.interpretations)} AI paragraph(s)"
    if node == "collection_comparison" and state.comparison is not None:
        filled = sum(1 for a in state.comparison.axes for c in a.cells if c.summary)
        return f"{filled} of {sum(len(a.cells) for a in state.comparison.axes)} cells with evidence"
    if node == "report_generator" and state.report is not None:
        return f"{len(state.report.gaps_and_conflicts)} gap(s) or conflict(s) listed"
    return ""


def missed_cache(state: ResearchState) -> bool:
    """True when a cache-only run stopped because something was never researched live."""
    return any(CACHE_MISS in error for error in state.errors)
