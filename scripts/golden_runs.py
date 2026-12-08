"""Golden runs (D10, D13): run the acceptance queries live, save them to the report library
(data/runs/, what the Streamlit app opens with no API calls) and write their PDFs to
output/golden/.

Uses API credits (OpenAI, Tavily, Serper): run it only on purpose. Results are cached in
data/cache.sqlite, so a second run of the same day costs nothing.

    uv run python scripts/golden_runs.py                 # every D13 query
    uv run python scripts/golden_runs.py "Dior FW2016"   # one or more of them
"""

import json
import sys
import time
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.graph.workflow import default_deps, run_research
from src.reports.pdf import write_pdf
from src.ui.library import save_entry

OUT = ROOT / "output" / "golden"

# D13 acceptance queries, as a user would type them.
QUERIES = [
    "Dior Fall/Winter 2007",
    "Jonathan Anderson at Loewe",
    "Dior + John Galliano + Fall/Winter 2007",
    "Galliano Dior vs Anderson Dior",
    "Luxury fashion trends this season",
    "Dior FW2016",
    "Dior Fall 2027",
    "Who is John Galliano?",
    "What was Dior like in the 1990s?",
    "Who is Jonathan Anderson?",
]


def run_one(raw: str, as_of: date) -> dict:
    started = time.time()
    state = run_research(raw, as_of=as_of, deps=default_deps(mode="read_write"))
    summary: dict = {"query": raw, "seconds": round(time.time() - started, 1), "errors": state.errors}
    if state.query is None or state.report is None:
        summary["saved"] = False
        return summary
    report = state.report
    library_path = save_entry(state.query, report)
    pdf_path = write_pdf(report, OUT / f"{library_path.stem}.pdf")
    header = report.header
    summary.update(
        saved=True,
        library=str(library_path.relative_to(ROOT)),
        pdf=str(pdf_path.relative_to(ROOT)),
        intent=state.query.intent.value,
        designers=[r.resolved_director_ids for r in state.resolutions],
        outcomes=[r.outcome for r in state.resolutions],
        sources=len(report.sources),
        context_sources=len(report.context_sources),
        claims=sum(1 for c in (state.analysis.claims if state.analysis else []) if c.claim.origin == "web"),
        ai_paragraphs=len(state.analysis.interpretations) if state.analysis else 0,
        images_verified=sum(1 for i in report.images if i.verification_status == "verified"),
        coverage=[c.note for c in state.coverage],
        notices=report.notices,
        gaps=report.gaps_and_conflicts,
        header={
            "headline": header.headline if header else None,
            "subtitle": header.subtitle if header else None,
            "status": header.status if header else None,
            "facts": {f.label: f.value for f in header.key_facts} if header else {},
            "timeline": [f"{e.when} {e.text}" for e in header.timeline] if header else [],
            "tenures": [f"{b.label} {b.years}" for b in header.tenures] if header else [],
            "uneven": header.uneven if header else False,
            "context": header.context_values if header else [],
        },
    )
    return summary


def main() -> None:
    load_dotenv(ROOT / ".env")
    queries = sys.argv[1:] or QUERIES
    as_of = date.today()
    OUT.mkdir(parents=True, exist_ok=True)
    summaries = []
    for raw in queries:
        print(f"→ {raw}", flush=True)
        summary = run_one(raw, as_of)
        summaries.append(summary)
        status = "saved" if summary.get("saved") else "NOT saved"
        print(f"  {status} in {summary['seconds']}s · sources {summary.get('sources', 0)} · claims "
              f"{summary.get('claims', 0)} · images {summary.get('images_verified', 0)} · errors {len(summary['errors'])}",
              flush=True)
    (OUT / "summary.json").write_text(json.dumps(summaries, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Summary: {OUT / 'summary.json'}")


if __name__ == "__main__":
    main()
