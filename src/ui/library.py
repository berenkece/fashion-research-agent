"""Ready-report library (M8, D10): finished reports saved as JSON in `data/runs/`.

A report is found by what was asked (intent, targets, topic, axes), not by the
wording or the date, so a guided-form choice opens a saved report instantly and
with no API call. Entries hold the report only: source and image URLs, never
image files (D9).
"""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from src.models.query import ResearchQuery
from src.models.report import ResearchReport

RUNS_DIR = Path(__file__).resolve().parents[2] / "data" / "runs"
_TARGET_KEYS = ("brand", "director", "season_type", "season_year", "line", "year_from", "year_to", "collection_name")


class LibraryEntry(BaseModel):
    key: str
    label: str
    saved_at: datetime
    query: ResearchQuery
    report: ResearchReport


def query_key(query: ResearchQuery) -> str:
    """Stable identity of a question: same choices -> same key, whatever the date or wording."""
    targets = [
        {k: _norm(getattr(t, k)) for k in _TARGET_KEYS if getattr(t, k) not in (None, "")}
        for t in query.targets
    ]
    payload = {
        "intent": query.intent.value,
        "targets": targets,
        "topic": _norm(query.topic),
        "season_context": query.season_context.model_dump(mode="json") if query.season_context else None,
        "axes": sorted(_norm(a) for a in query.comparison_axes),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def save_entry(query: ResearchQuery, report: ResearchReport, runs_dir: Path | None = None) -> Path:
    runs_dir = runs_dir or RUNS_DIR
    key = query_key(query)
    entry = LibraryEntry(key=key, label=query.raw_query or report.title, saved_at=datetime.now(UTC),
                         query=query, report=report)
    runs_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", entry.label.casefold()).strip("-")[:60] or "report"
    path = runs_dir / f"{slug}-{key}.json"
    path.write_text(entry.model_dump_json(indent=2), encoding="utf-8")
    return path


def load_entries(runs_dir: Path | None = None) -> list[LibraryEntry]:
    """Every readable entry, newest first; a broken file is skipped, never fatal."""
    runs_dir = runs_dir or RUNS_DIR
    entries = []
    for path in sorted(runs_dir.glob("*.json")) if runs_dir.is_dir() else []:
        try:
            entries.append(LibraryEntry.model_validate_json(path.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return sorted(entries, key=lambda e: e.saved_at, reverse=True)


def find_entry(query: ResearchQuery, entries: list[LibraryEntry]) -> LibraryEntry | None:
    key = query_key(query)
    return next((entry for entry in entries if entry.key == key), None)


def _norm(value):
    if isinstance(value, str):
        return " ".join(value.casefold().split())
    return getattr(value, "value", value)
