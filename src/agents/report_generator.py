"""report_generator (D7, D11, M5): deterministic assembly and Markdown rendering.

No LLM here: the report is built from the analysis (claims, interpretations,
gaps) and the validated evidence, so every sentence in it is traceable.
- Sections follow the intent's ReportSpec; split reports get one subsection per
  tenure or target.
- Facts carry [S#] citations and a status; source opinions are labelled as a
  critic's view or the house's own framing; AI paragraphs sit under
  "Analysis (AI interpretation)".
- "Gaps & Conflicts" and "References" are always present.
"""

from collections import Counter

from src.agents.fashion_analyst import ACROSS_PERIOD, humanize, report_subject
from src.models.analysis import AnalysisResult, SectionedClaim
from src.models.collection import Claim, ImageReference, Source
from src.models.comparison import Comparison
from src.models.query import ResearchQuery
from src.models.report import ReportSection, ResearchReport
from src.models.research import EvidenceItem, ResearchPlan, TaskCoverage
from src.reports.header import INTENT_LABEL, build_header
from src.reports.registry import COMPARISON, GAPS, REFERENCES, VISUAL, get_report_spec
from src.resolvers.entity_resolver import ResolutionResult

ANALYSIS_TITLE = "Analysis (AI interpretation)"
LEGEND = (
    "Facts cite their sources as [S#] with a status: *verified* (2+ tier-1/2 publishers, at least one "
    "independent of the house), *single source*, *unverified* (tier-3 sources only) or *conflicting*. "
    "*Tenure data* comes from the curated seed. AI interpretation is labelled as such."
)
CONTEXT_HEADING = (
    "**Context sources** (shown, not counted toward verification: season not confirmed, or outside the period)"
)
NO_IMAGES = "No verified image found."
HIDDEN_IMAGES = (
    "*{count} unverified image candidate(s) not shown (D9: source page not tier 1/2, or it does not name the target).*"
)
_STATUS_ORDER = {"verified": 0, "single_source": 1, "unverified": 2, "conflicting": 3}


def build_report(
    query: ResearchQuery,
    analysis: AnalysisResult,
    evidence: list[EvidenceItem],
    plan: ResearchPlan | None,
    coverage: list[TaskCoverage],
    errors: list[str],
    comparison: Comparison | None = None,
    images: list[ImageReference] | None = None,
    image_notes: list[str] | None = None,
    resolutions: list[ResolutionResult] | None = None,
    brand_names: dict[str, str] | None = None,
) -> ResearchReport:
    spec = get_report_spec(query.intent)
    sections: list[ReportSection] = []
    gaps: list[str] = []
    empty: list[str] = []
    for name in spec.sections:
        if name in (GAPS, REFERENCES, COMPARISON):
            sections.append(ReportSection(title=name))
        elif name == VISUAL:
            has_verified = any(image.verification_status == "verified" for image in images or [])
            note = None if has_verified else ((image_notes or [NO_IMAGES])[0])
            sections.append(ReportSection(title=name, note=note))
        else:
            section = _content_section(name, analysis, spec.section_limits.get(name))
            if section.is_empty():
                section.note = "No sourced information found for this section."
                empty.append(name)
            sections.append(section)
    if empty:
        gaps.append("No sourced information for: " + ", ".join(empty) + ".")

    counted = [item for item in evidence if any(s == "counted" for s in item.status_by_task.values())]
    context = [item for item in evidence if item not in counted]
    sources = [item.source for item in counted] + list(analysis.seed_sources)

    return ResearchReport(
        title=report_subject(query),
        intent=query.intent,
        header=build_header(query, resolutions or [], analysis, brand_names or {}),
        raw_query=query.raw_query,
        as_of_date=query.as_of_date,
        notices=list(analysis.notices),
        sections=sections,
        sources=sources,
        context_sources=[item.source for item in context],
        comparison=comparison,
        images=list(images or []),
        gaps_and_conflicts=_unique([
            *analysis.gaps, *(comparison.gaps if comparison else []), *_coverage_gaps(plan, coverage), *gaps,
            *(image_notes or []), *_error_gaps(errors),
        ]),
        errors=list(errors),
    )


def _content_section(name: str, analysis: AnalysisResult, limit: int | None = None) -> ReportSection:
    """`limit`: the most web claims shown per group, best sourced first. Conflicting ones always stay."""
    section = ReportSection(title=name)
    shown: Counter[str | None] = Counter()
    groups: dict[str, ReportSection] = {}

    def holder(group: str | None) -> ReportSection:
        if group is None:
            return section
        if group not in groups:
            groups[group] = ReportSection(title=group)
        return groups[group]

    for item in _ordered(c for c in analysis.claims if c.section == name):
        if limit is not None and item.claim.origin == "web" and item.claim.status != "conflicting":
            if shown[item.group] >= limit:
                continue
            shown[item.group] += 1
        holder(item.group).claims.append(item.claim)
    for item in analysis.interpretations:
        if item.section == name:
            holder(item.group).analysis.append(item.claim)
    if list(groups) == [ACROSS_PERIOD]:
        # Nothing here is tied to one tenure: no need for a lone catch-all column.
        lone = groups.pop(ACROSS_PERIOD)
        section.claims += lone.claims
        section.analysis += lone.analysis
    # Tenure groups in tenure order, the catch-all last.
    ordered = [g for g in groups if g != ACROSS_PERIOD] + [g for g in groups if g == ACROSS_PERIOD]
    section.subsections = [groups[g] for g in ordered]
    return section


def _ordered(items) -> list[SectionedClaim]:
    """Seed facts first, then facts by status, then source opinions."""
    def key(item: SectionedClaim):
        claim = item.claim
        return (claim.origin != "seed", claim.kind != "fact", _STATUS_ORDER.get(claim.status, 9))

    return sorted(items, key=key)


def _coverage_gaps(plan: ResearchPlan | None, coverage: list[TaskCoverage]) -> list[str]:
    descriptions = {task.task_id: task.description for task in plan.tasks} if plan else {}
    return [
        f"{humanize(descriptions.get(item.task_id, item.task_id))}: {item.note}."
        for item in coverage
        if not item.sufficient
    ]


def _error_gaps(errors: list[str]) -> list[str]:
    return ["Some steps failed, so this report may be incomplete (see Errors)."] if errors else []


# ------------------------------------------------------------------ Markdown


def render_markdown(report: ResearchReport) -> str:
    sources = {source.source_id: source for source in [*report.sources, *report.context_sources]}
    out: list[str] = [f"# {report.title}", ""]
    meta = INTENT_LABEL.get(report.intent, report.intent.value)
    if report.as_of_date:
        meta += f" · as of {report.as_of_date.isoformat()}"
    out += [f"*{meta}*", ""]
    if report.raw_query:
        out += [f"Query: “{report.raw_query}”", ""]
    for notice in report.notices:
        out += [f"> **Note:** {notice}", ""]
    out += [LEGEND, ""]
    for section in report.sections:
        if section.title == GAPS:
            out += [f"## {GAPS}", ""]
            out += [f"- {gap}" for gap in report.gaps_and_conflicts] or ["- None found."]
            out.append("")
        elif section.title == REFERENCES:
            out += _references(report)
        elif section.title == COMPARISON:
            out += _comparison(report.comparison, sources)
        elif section.title == VISUAL:
            out += _visual(section, report.images)
        else:
            out += _section(section, sources, level=2)
    if report.errors:
        out += ["## Errors", ""] + [f"- {error}" for error in report.errors] + [""]
    return "\n".join(out).rstrip() + "\n"


def _section(section: ReportSection, sources: dict[str, Source], level: int) -> list[str]:
    out = [f"{'#' * level} {section.title}", ""]
    out += [_claim_line(claim, sources) for claim in section.claims]
    if section.claims:
        out.append("")
    if section.analysis:
        out += [f"{'#' * (level + 1)} {ANALYSIS_TITLE}", ""]
        for claim in section.analysis:
            out += [f"{claim.text} {_based_on(claim)}".rstrip(), ""]
    for sub in section.subsections:
        out += _section(sub, sources, level + 1)
    if section.note and section.is_empty():
        out += [f"*{section.note}*", ""]
    return out


def _claim_line(claim: Claim, sources: dict[str, Source]) -> str:
    cites = _cites(claim)
    if claim.origin == "seed":
        return f"- {claim.text} {cites} — *tenure data*"
    if claim.kind == "interpretation":
        if claim.attribution == "house":
            house = sources[claim.source_ids[0]].publisher if claim.source_ids[0] in sources else "the house"
            label = f"House framing ({house})"
        else:
            label = "Designer's view" if claim.attribution == "designer" else "Critic's view"
        return f"- *{label}:* {claim.text} {cites}"
    status = claim.status.replace("_", " ")
    note = f"; {'; '.join(claim.notes)}" if claim.notes else ""
    return f"- {claim.text} {cites} — *{status}{note}*"


def _visual(section: ReportSection, images: list[ImageReference]) -> list[str]:
    out = [f"## {VISUAL}", ""]
    verified = [image for image in images if image.verification_status == "verified"]
    if not verified:
        return out + [f"*{section.note or NO_IMAGES}*", ""]
    targets = list(dict.fromkeys(image.target for image in verified))
    for target in targets:
        if len(targets) > 1 and target:
            out += [f"### {target}", ""]
        for image in (i for i in verified if i.target == target):
            out += [f"![{_alt(image.caption)}]({image.image_url})", ""]
            line = f"*{image.subject}* · Source: [{image.source_publisher or 'page'}]({image.source_url})"
            if image.source_tier:
                line += f" · tier {image.source_tier}"
            out += [line + f" · verified: {image.verification_reason}", ""]
            if image.fallback_note:
                out += [f"> {image.fallback_note}", ""]
    hidden = len(images) - len(verified)
    if hidden:
        out += [HIDDEN_IMAGES.format(count=hidden), ""]
    return out


def _alt(text: str) -> str:
    return text.replace("[", "(").replace("]", ")").replace("\n", " ")


def _comparison(comparison: Comparison | None, sources: dict[str, Source]) -> list[str]:
    out = [f"## {COMPARISON}", ""]
    if comparison is None or not comparison.axes:
        return out + ["*No comparison was produced (see Gaps & Conflicts).*", ""]
    # Summary table: axis x side, keywords + citations. Every axis has evidence on every side.
    out.append("| Axis | " + " | ".join(_cell_text(side) for side in comparison.sides) + " |")
    out.append("|---" * (len(comparison.sides) + 1) + "|")
    for axis in comparison.axes:
        cells = [_cell_text(f"{c.keywords or 'covered'} {_cites(c.summary)}") for c in axis.cells if c.summary]
        out.append(f"| {_cell_text(axis.axis)} | " + " | ".join(cells) + " |")
    out += ["", "*Table and summaries: AI summaries of the cited sources.*", ""]
    for axis in comparison.axes:
        out += [f"### {axis.axis}", ""]
        for cell in axis.cells:
            if cell.summary:
                out.append(f"- **{cell.side}:** {cell.summary.text} {_cites(cell.summary)}")
        out.append("")
        if axis.comparison:
            out += [f"*Comparison (AI interpretation):* {axis.comparison.text} {_based_on(axis.comparison)}", ""]
    return out


def _cell_text(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ").strip()


def _references(report: ResearchReport) -> list[str]:
    out = [f"## {REFERENCES}", ""]
    out += [_reference_line(source) for source in report.sources] or ["- No sources."]
    out.append("")
    if report.context_sources:
        out += [CONTEXT_HEADING, ""]
        out += [_reference_line(source) for source in report.context_sources]
        out.append("")
    return out


def _reference_line(source: Source) -> str:
    kind = "tenure data source" if source.source_type == "seed" else source.source_type
    parts = [f"- [{source.source_id}] {source.title} — {source.publisher}", f"tier {source.tier}", kind]
    if source.publication_date:
        parts.append(source.publication_date.isoformat())
    return " · ".join(parts) + f" · <{source.url}>"


def _cites(claim: Claim) -> str:
    return "".join(f"[{i}]" for i in claim.source_ids)


def _based_on(claim: Claim) -> str:
    return f"*(based on {_cites(claim)})*" if claim.source_ids else ""


def _unique(values) -> list:
    seen: list = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen

