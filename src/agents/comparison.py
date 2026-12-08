"""collection_comparison (D7, M6): compare the sides of a comparison query, axis by axis.

MODEL_SMART gets every side's claims (from fashion_analysis, grouped by target)
and the comparison axes (the user's, or brief §2.4's). Deterministic checks then:
- a side's summary may rest only on that side's claims (never on the other side's);
- a side with no valid claims on an axis gets no summary: "no evidence", and a gap;
- a comparison paragraph needs evidence on at least two sides;
- D11 content rules apply. No winner is picked; the prompt and the checks keep it neutral.
"""

from src.agents.claims import ClaimChecker
from src.agents.fashion_analyst import VIEW_LABEL, describe_target
from src.llm.client import LLMError, StructuredLLM
from src.models.analysis import AnalysisResult, SectionedClaim
from src.models.collection import Claim, Source
from src.models.comparison import (
    Comparison,
    ComparisonAxis,
    ComparisonCell,
    ComparisonDraft,
)
from src.models.query import ResearchQuery

COMPARISON_INSTRUCTIONS = """\
You compare the sides of a fashion research question, axis by axis.
Use only the claims listed. Each claim belongs to one side. Do not add facts, dates, names or events.

Rules:
- For every axis and every side: a summary of that side on that axis, from that side's claims only,
  with the claim ids you used, plus 3-8 keywords for a summary table. If the side has no claims on
  the axis, set keywords and summary to null and claim_ids to [] — never fill the gap from general knowledge.
- comparison: 2-3 sentences on how the sides differ or agree on the axis, only if at least two sides
  have claims on it; otherwise null.
- Write for a reader of the report, about the work: never mention "the claims" or claim status.
- Neutral and analytical. Do not pick a winner or rank the sides.
- When one side has far more evidence (for example a long tenure against a short one), say so.
- Claims marked "house framing" are a house describing its own work, not independent judgement.
- People: professional career facts only. No reasons for career exits, allegations, legal matters or quotes.
- Use the axis names and side labels exactly as listed.
"""


def side_labels(query: ResearchQuery) -> list[str]:
    """One label per target; the same labels fashion_analysis uses for its groups."""
    return [describe_target(target) for target in query.targets]


def run_comparison(
    query: ResearchQuery,
    analysis: AnalysisResult,
    sources: dict[str, Source],
    llm: StructuredLLM,
    model: str | None,
    temperature: float | None,
) -> tuple[Comparison, list[str]]:
    sides = side_labels(query)
    axes = list(query.comparison_axes)
    result = Comparison(sides=sides, axes=[_empty_axis(axis, sides) for axis in axes])
    by_side = {side: [c for c in analysis.claims if c.group == side] for side in sides}
    if not any(c.claim.origin == "web" for claims in by_side.values() for c in claims):
        result.gaps.append("No comparison: there are no sourced claims for any side.")
        result.axes = []
        return result, []
    if not model:
        result.gaps.append("No comparison: MODEL_SMART is not set.")
        result.axes = []
        return result, ["collection_comparison: MODEL_SMART is not set; no comparison"]
    try:
        draft = llm.parse(model=model, instructions=COMPARISON_INSTRUCTIONS,
                          user_input=_comparison_input(query, sides, axes, by_side),
                          schema=ComparisonDraft, temperature=temperature)
    except LLMError as exc:
        result.gaps.append("No comparison: the comparison step failed (see Errors).")
        result.axes = []
        return result, [f"collection_comparison: {exc}"]

    checker = ClaimChecker(sources=sources, contents={}, sections=axes, default_section=axes[0] if axes else "")
    ids_by_side = {side: {c.claim_id: c for c in claims} for side, claims in by_side.items()}
    drafts = {axis.axis.strip().casefold(): axis for axis in draft.axes}
    for axis in result.axes:
        found = drafts.get(axis.axis.casefold())
        if found is not None:
            _fill_axis(axis, found, ids_by_side, checker, result)
    result.dropped += checker.dropped
    _keep_shared_axes(result)
    return result, []


def _fill_axis(axis: ComparisonAxis, draft, ids_by_side: dict[str, dict[str, SectionedClaim]],
               checker: ClaimChecker, result: Comparison) -> None:
    side_drafts = {side.side.strip().casefold(): side for side in draft.sides}
    for cell in axis.cells:
        side_draft = side_drafts.get(cell.side.casefold())
        if side_draft is None or not side_draft.summary:
            continue
        own = ids_by_side.get(cell.side, {})
        basis = [own[i] for i in dict.fromkeys(side_draft.claim_ids) if i in own]
        foreign = [i for i in side_draft.claim_ids if i not in own]
        if foreign:
            result.dropped.append(f"{axis.axis} / {cell.side}: cited claims of another side or unknown: {foreign}")
        if not basis:
            continue
        reason = checker.content_violation(side_draft.summary, [])
        if reason:
            result.dropped.append(f"{axis.axis} / {cell.side}: {reason}")
            continue
        cell.keywords = (side_draft.keywords or "").strip() or None
        cell.summary = _ai_claim(side_draft.summary, basis)

    covered = [cell for cell in axis.cells if cell.summary is not None]
    if draft.comparison and len(covered) >= 2:
        everyone = {cid: claim for side in ids_by_side.values() for cid, claim in side.items()}
        basis = [everyone[i] for i in dict.fromkeys(draft.claim_ids) if i in everyone]
        reason = checker.content_violation(draft.comparison, [])
        if basis and not reason:
            axis.comparison = _ai_claim(draft.comparison, basis)
        else:
            result.dropped.append(f"{axis.axis}: comparison {reason or 'rests on no valid claims'}")


def _keep_shared_axes(result: Comparison) -> None:
    """Only axes with sourced material on every side are compared (user, 2026-12-08): an empty cell
    reads as a judgement on that side. What was left out is stated once, without naming a side."""
    left_out = [axis.axis for axis in result.axes if any(cell.summary is None for cell in axis.cells)]
    result.axes = [axis for axis in result.axes if all(cell.summary is not None for cell in axis.cells)]
    if not result.axes:
        result.gaps.append("No comparison: no theme has sourced material on every side.")
    elif left_out:
        result.gaps.append(f"Comparison — left out, not enough sourced material on every side: {', '.join(left_out)}.")


def _comparison_input(query: ResearchQuery, sides: list[str], axes: list[str],
                      by_side: dict[str, list[SectionedClaim]]) -> str:
    lines = [f"Question: {query.raw_query}", f"As of: {query.as_of_date.isoformat()}",
             "Axes: " + "; ".join(axes), "Sides: " + "; ".join(sides)]
    for side in sides:
        lines.append(f"\nClaims for side “{side}”:")
        claims = by_side[side]
        if not claims:
            lines.append("(none)")
        for item in claims:
            claim = item.claim
            framing = VIEW_LABEL.get(claim.attribution or "", claim.kind)
            status = "tenure data" if claim.origin == "seed" else claim.status
            lines.append(f"{item.claim_id} ({framing}, {status}) {claim.text}")
    return "\n".join(lines)


def _empty_axis(axis: str, sides: list[str]) -> ComparisonAxis:
    return ComparisonAxis(axis=axis, cells=[ComparisonCell(side=side) for side in sides])


def _ai_claim(text: str, basis: list[SectionedClaim]) -> Claim:
    source_ids = list(dict.fromkeys(s for item in basis for s in item.claim.source_ids))
    return Claim(text=text.strip(), kind="interpretation", source_ids=source_ids, status="unverified", origin="ai")
