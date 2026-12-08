"""evidence_validator (D8), deterministic part.

For every retrieved page: drop forums/social media, de-duplicate, check that the
page actually mentions the task's brand / designer / year, assign a tier and a
publisher, rank by tier, and decide whether each task has enough independent
tier-1/2 publishers. Claim extraction and claim-level date/tenure checks are
LLM work and come in M5.

Per task, a kept page is `counted` (counts toward coverage) or context only:
- collection tasks: the URL slug/title must name the target season. Another
  season or line there -> rejected; no season there -> `season_unconfirmed`.
- period tasks: the page must name a year or decade in the period, else `background`.
- a page under another line's name (task.excluded_terms) is rejected.
"""

import re
import unicodedata
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel

from src.models.collection import Source
from src.models.research import (
    EvidenceItem,
    EvidenceStatus,
    RejectedResult,
    ResearchPlan,
    RetrievedResult,
    SearchTask,
    TaskCoverage,
)
from src.utils.seasons import SeasonMention, find_season_mentions, mentions_period
from src.utils.source_utils import SourceClassifier, url_key

MIN_STRONG_PUBLISHERS = 2  # D8: >= 2 independent tier-1/2 sources


class ValidationOutcome(BaseModel):
    evidence: list[EvidenceItem]
    rejected: list[RejectedResult]
    coverage: list[TaskCoverage]


def validate_evidence(
    plan: ResearchPlan,
    retrieved: list[RetrievedResult],
    classifier: SourceClassifier,
    retrieved_at: datetime | None = None,
) -> ValidationOutcome:
    retrieved_at = retrieved_at or datetime.now(UTC)
    tasks = {task.task_id: task for task in plan.tasks}
    kept: dict[str, dict] = {}  # url_key -> accumulated item
    rejected: list[RejectedResult] = []
    seen_rejections: set[tuple[str, str]] = set()

    def reject(item: RetrievedResult, reason: str) -> None:
        key = (url_key(item.result.url), item.task_id)
        if key not in seen_rejections:
            seen_rejections.add(key)
            rejected.append(RejectedResult(url=item.result.url, title=item.result.title, task_id=item.task_id, reason=reason))

    for order, item in enumerate(retrieved):
        task = tasks.get(item.task_id)
        if task is None:
            continue
        result = item.result
        classification = classifier.classify(result.url)
        if classification.blocked_reason:
            reject(item, classification.blocked_reason)
            continue
        matched, missing = _relevance(task, f"{result.title}\n{result.content}")
        if missing:
            reject(item, f"not about this task: no mention of {' / '.join(missing[0][:3])}")
            continue
        status, note, reason = _task_status(task, result.url, result.title, result.content)
        if reason:
            reject(item, reason)
            continue

        key = url_key(result.url)
        entry = kept.get(key)
        if entry is None:
            entry = kept[key] = {
                "order": order,
                "result": result,
                "class": classification,
                "task_ids": [],
                "matched": [],
                "status": {},
                "notes": [],
            }
        if task.task_id not in entry["task_ids"]:
            entry["task_ids"].append(task.task_id)
        entry["matched"] = _merge(entry["matched"], matched)
        entry["status"][task.task_id] = _better(entry["status"].get(task.task_id), status)
        if note and note not in entry["notes"]:
            entry["notes"].append(note)
        if len(result.content) > len(entry["result"].content):
            entry["result"] = result

    ranked = sorted(
        kept.values(),
        key=lambda e: (
            "counted" not in e["status"].values(),  # pages that count for some task first
            e["class"].tier,
            -(e["result"].score or 0.0),
            e["order"],
        ),
    )
    evidence = []
    for number, entry in enumerate(ranked, start=1):
        result, classification = entry["result"], entry["class"]
        source = Source(
            source_id=f"S{number}",
            title=result.title,
            publisher=classification.publisher,
            url=result.url,
            publication_date=result.published_date,
            source_type=classification.source_type,
            tier=classification.tier,
            retrieved_at=retrieved_at,
        )
        evidence.append(
            EvidenceItem(
                source=source,
                task_ids=entry["task_ids"],
                content=result.content,
                matched_terms=entry["matched"],
                score=result.score,
                status_by_task=entry["status"],
                notes=entry["notes"],
            )
        )

    coverage = [_coverage(task, evidence) for task in plan.tasks]
    return ValidationOutcome(evidence=evidence, rejected=rejected, coverage=coverage)


def _coverage(task: SearchTask, evidence: list[EvidenceItem]) -> TaskCoverage:
    items = [item for item in evidence if item.counts_for(task.task_id)]
    context = [item for item in evidence if task.task_id in item.task_ids and not item.counts_for(task.task_id)]
    strong = _unique(item.source.publisher for item in items if item.source.tier <= 2)
    # D8 (v5): a house's own site can be one of the two sources, never both;
    # at least one must be an independent publisher.
    independent = _unique(
        item.source.publisher for item in items if item.source.tier <= 2 and item.source.source_type != "official"
    )
    sufficient = len(strong) >= MIN_STRONG_PUBLISHERS and bool(independent)
    if sufficient:
        note = f"{len(strong)} independent tier-1/2 publishers"
        if len(independent) < len(strong):
            note = f"{len(strong)} tier-1/2 publishers incl. the house's own site ({len(independent)} independent)"
    elif len(strong) >= MIN_STRONG_PUBLISHERS:
        note = f"official house sites only ({', '.join(strong)}); facts would be single_source"
    elif strong and not independent:
        note = f"only the house's own site ({strong[0]}); facts would be single_source"
    elif strong:
        note = f"only one tier-1/2 publisher ({strong[0]}); facts would be single_source"
    elif items:
        note = "tier-3 sources only; facts would be unverified"
    elif context:
        note = "no sources confirmed for this task"
    else:
        note = "no relevant sources found"
    if context:
        kinds = " / ".join(_unique(item.status_by_task[task.task_id].replace("_", " ") for item in context))
        note += f"; {len(context)} more shown as context only ({kinds})"
    return TaskCoverage(
        task_id=task.task_id,
        sufficient=sufficient,
        strong_publishers=strong,
        independent_publishers=independent,
        source_ids=[item.source.source_id for item in items],
        context_source_ids=[item.source.source_id for item in context],
        note=note,
    )


# ------------------------------------------------- season, line and period


_STATUS_RANK: dict[EvidenceStatus, int] = {"counted": 0, "season_unconfirmed": 1, "background": 2}


def _better(current: EvidenceStatus | None, new: EvidenceStatus) -> EvidenceStatus:
    return new if current is None or _STATUS_RANK[new] < _STATUS_RANK[current] else current


def identity_text(url: str, title: str) -> str:
    return _identity_text(url, title)


def mentions_any(text: str, terms: list[str]) -> bool:
    """Accent-insensitive, whole-word: does the text name any of the terms?"""
    folded = _fold(re.sub(r"[^\w]+", " ", text))
    return any(_mentions(folded, term) for term in terms)


def _identity_text(url: str, title: str) -> str:
    """What a page says it is about: URL path (slug) + title. Body text is not
    used here: reviews mention other seasons and lines in passing."""
    path = unquote(urlsplit(url).path)
    return f"{path}\n{title}"


def _task_status(task: SearchTask, url: str, title: str, content: str) -> tuple[EvidenceStatus, str | None, str | None]:
    """(status, context note, rejection reason). A reason means: reject the page for this task."""
    identity = _identity_text(url, title)
    slug_text = _fold(re.sub(r"[^\w]+", " ", identity))
    for term, lines in task.excluded_terms.items():
        if _mentions(slug_text, term):
            return "counted", None, f"other line: page is about {term} ({lines}), task is {_line(task)}"

    if task.seasons and task.season_year:
        verdict, mention = _season_verdict(task, find_season_mentions(identity, reference_year=task.season_year))
        if verdict == "mismatch":
            return "counted", None, f"wrong season: page names {_mention_label(mention)}, task is {_task_season_label(task)}"
        if verdict == "unknown":
            return "season_unconfirmed", "season not named in URL/title", None

    has_period = task.year_from is not None or task.year_to is not None
    if has_period and not mentions_period(f"{identity}\n{content}", task.year_from, task.year_to):
        return "background", "no year or decade in the period named", None
    return "counted", None, None


def _season_verdict(task: SearchTask, mentions: list[SeasonMention]) -> tuple[str, SeasonMention | None]:
    return season_verdict(task.seasons, task.season_year, task.line, mentions)


def season_verdict(
    seasons: list, year: int | None, line, mentions: list[SeasonMention]
) -> tuple[str, SeasonMention | None]:
    """match: a mention names the target season/year/line; unknown: none named,
    or only one that may be it (bare "Couture 2016" for a fall couture target);
    mismatch: only other seasons, years or lines named. Shared with image checks (D9)."""
    if not mentions:
        return "unknown", None
    target = set(seasons)
    maybe = False
    for mention in mentions:
        if mention.year != year:
            continue
        if mention.line and line and mention.line != line:
            continue
        candidates = set(mention.candidates)
        if candidates <= target:
            return "match", mention
        if candidates & target:
            maybe = True
    return ("unknown", None) if maybe else ("mismatch", mentions[0])


def _mention_label(mention: SeasonMention | None) -> str:
    if mention is None:
        return "another season"
    label = f"{'/'.join(c.value for c in mention.candidates)} {mention.year}"
    return f"{label} ({mention.line.value})" if mention.line else label


def _task_season_label(task: SearchTask) -> str:
    label = f"{'/'.join(s.value for s in task.seasons)} {task.season_year}"
    return f"{label} ({task.line.value})" if task.line else label


def _line(task: SearchTask) -> str:
    return task.line.value if task.line else "another line"


# ----------------------------------------------------------------- relevance


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def _mentions(text: str, term: str) -> bool:
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(word) for word in _fold(term).split()) + r"(?!\w)"
    return re.search(pattern, text) is not None


def _relevance(task: SearchTask, text: str) -> tuple[list[str], list[list[str]]]:
    """(matched terms, groups with no match)."""
    folded = _fold(text)
    matched: list[str] = []
    missing: list[list[str]] = []
    for group in task.required_terms:
        hits = [term for term in group if _mentions(folded, term)]
        if hits:
            matched.append(hits[0])
        else:
            missing.append(group)
    return matched, missing


def _merge(left: list[str], right: list[str]) -> list[str]:
    return _unique([*left, *right])


def _unique(values) -> list:
    seen: list = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen
