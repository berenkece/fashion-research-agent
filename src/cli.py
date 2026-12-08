"""CLI: the research report (M5), or the pipeline trace (M4 view).

    uv run python -m src.cli "Dior Fall/Winter 2007"                  # Markdown report
    uv run python -m src.cli "Dior FW2011" --as-of 2026-11-30 --trace --show-rejected
    uv run python -m src.cli "Who is John Galliano?" --json
    uv run python -m src.cli "Dior FW2016" --pdf                     # also writes output/dior-...pdf
"""

import argparse
import sys
from datetime import date
from functools import cache
from pathlib import Path

from dotenv import load_dotenv

from src.agents.report_generator import render_markdown
from src.config import ConfigError
from src.graph.state import ResearchState
from src.graph.workflow import run_research
from src.resolvers.entity_resolver import EntityResolver


def render(state: ResearchState, show_rejected: bool = False) -> str:
    lines: list[str] = [f"Query: {state.raw_query}   (as of {state.as_of_date.isoformat()})"]
    query = state.query
    if query is not None:
        lines.append(f"Intent: {query.intent.value}")
        if query.topic:
            lines.append(f"Topic: {query.topic}")
        if query.season_context:
            lines.append(f"Season context: {query.season_context.season_type.value} {query.season_context.year}")
        lines += [f"  · {note}" for note in query.parse_notes]
        for number, target in enumerate(query.targets, start=1):
            lines.append("")
            lines.append(f"Target {number}: {_target_label(target)}")
            designers = _designers(state, target.resolved_director_ids) or "—"
            lines.append(f"  Designer(s): {designers}   [{target.resolution_outcome or 'not resolved'}]")
            lines += [f"  · {note}" for note in target.resolution_notes]

    if state.plan is not None:
        lines += ["", "Research plan"]
        for task in state.plan.tasks:
            lines.append(f"  {task.task_id}  {task.description}")
            for index, queries in enumerate(task.query_rounds):
                tag = "search" if index == 0 else f"retry {index}"
                ran = " (ran)" if index < state.research_round else ""
                lines.append(f"      {tag}{ran}: " + " | ".join(queries))
            for site in task.site_searches:
                ran = " (ran)" if state.research_round else ""
                lines.append(f"      official site{ran}: {site.query}  [{', '.join(site.domains)}]")
        lines += [f"  · {note}" for note in state.plan.notes]

    if state.plan is not None and state.research_round:
        summary = f"{len(state.evidence)} kept, {len(state.rejected)} rejected, {state.research_round} search round(s)"
        lines += ["", f"Validated sources ({summary})"]
        for item in state.evidence:
            source = item.source
            published = source.publication_date.isoformat() if source.publication_date else "date n/a"
            lines.append(f"  [{source.source_id}] tier {source.tier} · {source.publisher} · {source.source_type} · {published}")
            lines.append(f"       {source.title}")
            lines.append(f"       {source.url}")
            lines.append(f"       tasks: {', '.join(item.task_ids)}   mentions: {', '.join(item.matched_terms) or '—'}")
            context = [f"{task_id}: {status.replace('_', ' ')}" for task_id, status in item.status_by_task.items()
                       if status != "counted"]
            if context:
                lines.append(f"       context only, not counted ({'; '.join(context)})")
        if state.coverage:
            lines += ["", "Coverage"]
            for coverage in state.coverage:
                mark = "OK " if coverage.sufficient else "LOW"
                lines.append(f"  {coverage.task_id}  {mark}  {coverage.note}")
        if show_rejected and state.rejected:
            lines += ["", "Rejected"]
            for rejected in state.rejected:
                lines.append(f"  - {rejected.task_id} {rejected.url}: {rejected.reason}")

    if state.images or state.image_notes:
        verified = [i for i in state.images if i.verification_status == "verified"]
        lines += ["", f"Images: {len(verified)} verified, {len(state.images) - len(verified)} unverified"]
        for image in verified:
            fallback = f" (fallback: {image.subject})" if image.fallback_note else ""
            lines.append(f"  [{image.image_id}] {image.target}{fallback} · {image.source_publisher} · {image.image_url}")
        lines += [f"  · {note}" for note in state.image_notes]

    if state.analysis is not None:
        analysis = state.analysis
        web = sum(1 for c in analysis.claims if c.claim.origin == "web")
        summary = (
            f"Analysis: {web} sourced claim(s), {len(analysis.claims) - web} tenure fact(s), "
            f"{len(analysis.interpretations)} AI paragraph(s), {len(analysis.dropped)} dropped"
        )
        lines += ["", summary]
        lines += [f"  - dropped: {reason}" for reason in analysis.dropped]

    if state.comparison is not None:
        comparison = state.comparison
        filled = sum(1 for axis in comparison.axes for cell in axis.cells if cell.summary)
        total = sum(len(axis.cells) for axis in comparison.axes)
        summary = (
            f"Comparison: {len(comparison.axes)} axes × {len(comparison.sides)} sides, "
            f"{filled}/{total} cells with evidence, {len(comparison.dropped)} dropped"
        )
        lines += ["", summary]
        lines += [f"  - dropped: {reason}" for reason in comparison.dropped]

    if state.errors:
        lines += ["", "Errors"]
        lines += [f"  ! {error}" for error in state.errors]
    return "\n".join(lines)


def _target_label(target) -> str:
    season = ""
    if target.season_type:
        season = f"{target.season_type.value} {target.season_year}"
    elif target.season_candidates:
        season = " or ".join(f"{kind.value} {target.season_year}" for kind in target.season_candidates)
    elif target.year_from or target.year_to:
        season = f"{target.year_from or '…'}–{target.year_to or '…'}"
    parts = [target.brand, target.director, season, target.line.value if target.line else None, target.collection_name]
    return " · ".join(part for part in parts if part) or "(empty)"


@cache
def _director_names() -> dict[str, str]:
    return {director_id: row.name for director_id, row in EntityResolver().directors.items()}


def _designers(state: ResearchState, ids: list[str]) -> str:
    # Names only for display; ids are what the pipeline uses.
    names = _director_names()
    return " & ".join(names.get(i, i) for i in ids)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.cli", description="Fashion research agent")
    parser.add_argument("query", help='e.g. "Dior Fall/Winter 2007"')
    parser.add_argument("--as-of", type=date.fromisoformat, default=None, help="reference date, YYYY-MM-DD")
    parser.add_argument("--trace", action="store_true", help="show the pipeline (target, plan, sources) instead of the report")
    parser.add_argument("--show-rejected", action="store_true", help="with --trace: also list rejected search results")
    parser.add_argument("--json", action="store_true", help="print the full state as JSON")
    parser.add_argument("--pdf", nargs="?", const="", default=None, metavar="PATH",
                        help="also write the report as a PDF (default: output/<title>-<date>.pdf)")
    args = parser.parse_args(argv)

    load_dotenv()
    try:
        state = run_research(args.query, as_of=args.as_of)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(state.model_dump_json(indent=2))
    elif args.trace or state.report is None:
        print(render(state, args.show_rejected))
    else:
        print(render_markdown(state.report))
    if args.pdf is not None and state.report is not None:
        from src.reports.pdf import (
            write_pdf,  # WeasyPrint loads only when a PDF is asked for
        )

        try:
            path = write_pdf(state.report, Path(args.pdf) if args.pdf else None)
        except OSError as exc:  # e.g. Pango/GLib libraries missing
            print(f"PDF not written: {exc}", file=sys.stderr)
            return 3
        print(f"PDF written: {path}", file=sys.stderr)
    return 0 if state.query is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
