"""Claims (D8): LLM extraction from source text, then deterministic checks.

- extract_claims(): MODEL_FAST reads one task's counted sources and returns claims,
  each bound to the source ids it came from.
- ClaimChecker: drops unsourced claims and claims that break D11 content rules,
  computes each claim's status from its sources, and flags show-date conflicts,
  disagreements with seed tenures and possibly outdated seed rows.

Nothing here names a house or designer; everything comes from the sources, the
seed and config/content_rules.yaml.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from functools import cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from src.llm.client import StructuredLLM
from src.models.analysis import ClaimDraft, ClaimExtraction
from src.models.collection import Claim, ClaimStatus, Source
from src.models.query import Line, ResearchTarget
from src.models.research import EvidenceItem, SearchTask
from src.resolvers.entity_resolver import EntityResolver
from src.utils.seasons import SeasonMention, find_season_mentions, season_for_line

RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "content_rules.yaml"
_SAYS = re.compile(
    r"\b(?:said|says|saying|told|described|describes|explained|explains|called|calls|sees|saw|views|viewed|considers|"
    r"believes|believed|thinks|thought|cited|cites|credits|credited|framed|frames|stated|states|according to)\b",
    re.IGNORECASE,
)
_DISMISSED = re.compile(r"\b(?:fired|sacked|axed)\b", re.IGNORECASE)
MAX_NAMED_SEASONS = 10
MAX_VALUE_WORDS = 8  # a disagreeing date, number or name, not a sentence
MAX_SOURCE_CHARS = 2500  # per source in the extraction prompt
# An event this close to a seed date is the same event (dates are approximate in sources).
SAME_EVENT_DAYS = 120

EXTRACTION_INSTRUCTIONS = """\
You extract statements from fashion sources for a research report.
Use only the sources given. Never add knowledge of your own.

Rules:
- One statement per claim, paraphrased in your own words, one sentence. No copied sentences, no quotations.
- Cite every listed source that states it. If several sources state the same thing, output one claim with all their ids.
- kind = fact for checkable information: dates, places, names, numbers, what was shown.
  kind = opinion for judgements and framing: a critic's assessment, or a house describing its own work.
- Only statements about the research target. Skip navigation text, adverts and other designers, houses or seasons.
- Favour the design work over biography: silhouettes, materials, techniques, motifs, references and
  inspirations, named pieces, named collections or shows (house, season, year), what the work changed at a
  house or in fashion, and how critics and the industry read it. Keep biography to what a section asks for.
- Named collections: one claim per collection, up to six, starting with those that several sources name. Say what
  was distinctive in the clothes.
- When listed sources give different dates, numbers or names for the same fact, state the version with the
  stronger sources, cite only the sources that state it, and put the other version in disagreement.
- Tenure data is already known (listed below); do not restate it unless a source gives a different date or name.
- People: professional, publicly documented career facts only. State a career exit as a fact with the accurate
  verb and the date: "dismissed" when the house ended it, "left" when it was by choice or agreement.
  Never give reasons, allegations, legal proceedings, quotes or video content, even if a source discusses them.
  Never soften a dismissal into a departure.
- File each claim under the section whose description fits best, using the section name exactly as listed.
- show_date, venue, credited_designers, career_event, collection_house and collection_season: fill them only
  when the statement itself says so. Name a collection only for a specific show or season, never a whole era.
"""


class ContentRules(BaseModel):
    excluded_terms: list[str] = Field(default_factory=list)
    max_quoted_words: int = 6
    max_copied_words: int = 12


@cache
def load_content_rules(path: Path = RULES_PATH) -> ContentRules:
    return ContentRules.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


# ------------------------------------------------------------------ extraction


def extraction_input(
    task: SearchTask,
    target_description: str,
    tenure_lines: list[str],
    section_guides: dict[str, str],
    items: list[EvidenceItem],
    as_of: date,
    collections: list[str] | None = None,
) -> str:
    parts = [f"Research target: {target_description}", f"As of: {as_of.isoformat()}"]
    if tenure_lines:
        parts.append("Known from curated tenure data:\n" + "\n".join(f"- {line}" for line in tenure_lines))
    parts.append("Sections:\n" + "\n".join(f"- {name}: {guide}" for name, guide in section_guides.items()))
    if collections:
        parts.append("Seasons named in the sources. File one claim under Key collections for each that the sources "
                     "describe, up to six, across different years and houses, with what was distinctive in the clothes:\n"
                     + "\n".join(f"- {line}" for line in collections))
    blocks = []
    for item in items:
        source = item.source
        header = f"[{source.source_id}] {source.publisher} (tier {source.tier}, {source.source_type}) — {source.title}"
        blocks.append(f"{header}\n{item.content[:MAX_SOURCE_CHARS]}")
    parts.append("Sources:\n\n" + "\n\n".join(blocks))
    return "\n\n".join(parts)


def extract_claims(
    llm: StructuredLLM, *, model: str, temperature: float | None, user_input: str
) -> list[ClaimDraft]:
    """One structured call per task. Raises LLMError on failure."""
    result = llm.parse(
        model=model, instructions=EXTRACTION_INSTRUCTIONS, user_input=user_input,
        schema=ClaimExtraction, temperature=temperature,
    )
    return list(result.claims)


# ---------------------------------------------------------------------- status


def claim_status(source_ids: list[str], sources: dict[str, Source]) -> ClaimStatus:
    """D8 (v5): >= 2 tier-1/2 publishers with at least one independent (not the
    house itself) -> verified; one tier-1/2 publisher, or the house alone ->
    single_source; tier 3 only -> unverified."""
    cited = [sources[i] for i in source_ids if i in sources]
    strong = {s.publisher for s in cited if s.tier <= 2}
    independent = {s.publisher for s in cited if s.tier <= 2 and s.source_type != "official"}
    if len(strong) >= 2 and independent:
        return "verified"
    if strong:
        return "single_source"
    return "unverified"


# ---------------------------------------------------------------------- checks


@dataclass
class CheckedClaim:
    """A kept claim plus the structured details the cross-claim checks need."""

    claim: Claim
    section: str
    task_id: str
    designers: list[str]
    show_date: date | None = None
    venue: str | None = None
    collection: tuple[str | None, str | None] = (None, None)  # house, season text
    credited_designers: list[str] = field(default_factory=list)
    event: tuple[str, str | None, str, date | None] | None = None  # person, house, event, date


@dataclass
class ClaimChecker:
    sources: dict[str, Source]
    contents: dict[str, str]  # source_id -> page text, for the copied-text check
    sections: list[str]  # content sections of the report spec
    default_section: str
    rules: ContentRules = field(default_factory=load_content_rules)
    dropped: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)  # gap lines: sources that disagree on a fact

    def check(self, draft: ClaimDraft, task_id: str, allowed_ids: set[str]) -> CheckedClaim | None:
        """A Claim with status, or None (dropped; the reason goes to `dropped`)."""
        ids = [i for i in dict.fromkeys(draft.source_ids) if i in allowed_ids]
        if not ids:
            self.dropped.append(f"{task_id}: no valid source id: {draft.text[:80]}")
            return None
        reason = self.content_violation(draft.text, ids)
        if reason:
            self.dropped.append(f"{task_id}: {reason}")
            return None
        # The designer's own view only when the statement says it is theirs ("has said", "sees ... as").
        own_view = draft.designers_own_view and bool(_SAYS.search(draft.text))
        is_opinion = draft.kind == "opinion" or own_view
        attribution = None
        if is_opinion:
            house = all(self.sources[i].source_type == "official" for i in ids)
            attribution = "designer" if own_view else "house" if house else "critic"
        text = draft.text.strip()
        if draft.career_event is not None and draft.career_event.event == "dismissed":
            text = _DISMISSED.sub("dismissed", text)  # D11: the neutral, accurate verb
        claim = Claim(
            text=text, kind="interpretation" if is_opinion else "fact", source_ids=ids,
            status=claim_status(ids, self.sources), origin="web", attribution=attribution,
        )
        self._mark_disagreement(claim, draft, allowed_ids)
        event = None
        if draft.career_event is not None:
            ev = draft.career_event
            event = (ev.person, ev.house, ev.event, parse_partial_date(ev.date))
        return CheckedClaim(
            claim=claim, section=self.section_for(draft.section), task_id=task_id, designers=list(draft.designers),
            show_date=parse_full_date(draft.show_date), venue=(draft.venue or "").strip() or None,
            collection=((draft.collection_house or "").strip() or None, (draft.collection_season or "").strip() or None),
            credited_designers=list(draft.credited_designers), event=event,
        )

    def _mark_disagreement(self, claim: Claim, draft: ClaimDraft, allowed_ids: set[str]) -> None:
        """D8: sources that disagree on a fact make it conflicting. The other version counts only
        if it really is in the page of the source said to state it."""
        if draft.disagreement is None or claim.kind != "fact":
            return
        value = draft.disagreement.value.strip()
        wanted = _words(value)
        if not wanted or len(wanted) > MAX_VALUE_WORDS:
            return
        others = [
            i for i in dict.fromkeys(draft.disagreement.source_ids)
            if i in allowed_ids and i not in claim.source_ids and _contains(_words(self.contents.get(i, "")), wanted)
        ]
        if not others or _contains(_words(claim.text), wanted) or self.content_violation(value, []):
            return
        claim.status = "conflicting"
        claim.notes.append(f"other sources say {value}")
        cited = "".join(f"[{i}]" for i in others)
        self.conflicts.append(f"Conflict — {claim.text.rstrip('.')} {_cite(claim)}; {cited} says {value} instead.")

    def section_for(self, name: str) -> str:
        if name in self.sections:
            return name
        folded = {section.casefold(): section for section in self.sections}
        return folded.get(name.strip().casefold(), self.default_section)

    def content_violation(self, text: str, source_ids: list[str]) -> str | None:
        """D11: excluded topics, quotations and copied text."""
        folded = _fold(text)
        for term in self.rules.excluded_terms:
            if re.search(r"(?<!\w)" + re.escape(_fold(term)) + r"(?!\w)", folded):
                return "content rule (D11): excluded topic"
        for quoted in re.findall(r"[\"“”«»]([^\"“”«»]+)[\"“”«»]", text):
            if len(quoted.split()) >= self.rules.max_quoted_words:
                return "content rule (D11): quotation"
        size = self.rules.max_copied_words
        words = _words(text)
        if len(words) >= size:
            grams = {tuple(words[i : i + size]) for i in range(len(words) - size + 1)}
            for source_id in source_ids:
                page = _words(self.contents.get(source_id, ""))
                if any(tuple(page[i : i + size]) in grams for i in range(len(page) - size + 1)):
                    return "content rule (D11): copied from the source"
        return None


def designed_by(
    resolver: EntityResolver, house: str, mention: SeasonMention, director_ids: set[str]
) -> bool | None:
    """Whether the tenure data credits one of these designers with a house's season (any line the
    mention allows). None when the tenure data does not say."""
    if resolver.find_brand(house) is None:
        return None
    credited: set[str] = set()
    for line in [mention.line] if mention.line else list(Line):
        for candidate in mention.candidates:
            season = season_for_line(candidate, line)
            if season is not None:
                target = ResearchTarget(brand=house, season_type=season, season_year=mention.year, line=line)
                credited |= set(resolver.resolve(target).resolved_director_ids)
    return bool(credited & director_ids) if credited else None


def named_collections(
    items: list[EvidenceItem], resolver: EntityResolver, director_ids: set[str], houses: list[str], as_of: date,
    year_from: int | None = None, year_to: int | None = None,
) -> list[str]:
    """Seasons the sources name, best sourced first: "Spring 2010 [S1][S4]". Left out: seasons outside
    the period, and those of a house in the page title that the tenure data gives to someone else."""
    found: dict[tuple, tuple[str, list[str], int]] = {}
    for item in items:
        title = _words(item.source.title)
        in_title = [h for h in houses if _contains(title, _words(h))]
        for mention in find_season_mentions(f"{item.source.title}\n{item.content}", reference_year=as_of.year):
            if (year_from and mention.year < year_from) or (year_to and mention.year > year_to):
                continue
            if director_ids and in_title and all(
                designed_by(resolver, h, mention, director_ids) is False for h in in_title
            ):
                continue
            text, ids, tier = found.get((tuple(mention.candidates), mention.year), (mention.text, [], 9))
            if item.source.source_id not in ids:
                ids = [*ids, item.source.source_id]
            found[(tuple(mention.candidates), mention.year)] = (text, ids, min(tier, item.source.tier))
    ranked = sorted(found.values(), key=lambda entry: (entry[2], -len(entry[1])))
    return [f"{text} {''.join(f'[{i}]' for i in ids)}" for text, ids, _ in ranked[:MAX_NAMED_SEASONS]]


def drop_other_designers_collections(
    claims: list[CheckedClaim], resolver: EntityResolver, director_ids: set[str], as_of: date
) -> tuple[list[CheckedClaim], list[str]]:
    """Leave out collections the tenure data gives to someone else (D4): a page about a house's later
    season may still mention a former designer. `director_ids`: whom the report is about; empty for
    period reports, where each claim is checked against the designers it names."""
    report_ids = director_ids
    kept, dropped = [], []
    for checked in claims:
        director_ids = report_ids or {
            d.director_id for name in checked.designers if (d := resolver.find_director(name)) is not None
        }
        house, season = checked.collection
        mentions = find_season_mentions(season or "", reference_year=as_of.year)
        if house and mentions and director_ids and designed_by(resolver, house, mentions[0], director_ids) is False:
            dropped.append(f"{checked.task_id}: another designer's collection (tenure data): {house} {season}")
        else:
            kept.append(checked)
    return kept, dropped


def drop_softened_dismissals(
    claims: list[CheckedClaim], resolver: EntityResolver
) -> tuple[list[CheckedClaim], list[str]]:
    """D11: a dismissal is never reported as "left". The tenure data states the exit instead."""
    kept, dropped = [], []
    for checked in claims:
        person, house, event, when = checked.event or (None, None, None, None)
        brand = resolver.find_brand(house) if house else None
        director = resolver.find_director(person) if person else None
        ended = resolver.dismissals(brand.brand_id, director.director_id) if brand and director else []
        if event == "left" and any(when is None or t.end_date.year == when.year for t in ended):
            dropped.append(f"{checked.task_id}: content rule (D11): softens a dismissal: {checked.claim.text[:80]}")
        else:
            kept.append(checked)
    return kept, dropped


def mark_show_date_conflicts(claims: list[CheckedClaim], label: str) -> list[str]:
    """D8: different show dates for the same target -> those claims are conflicting."""
    dated = [c for c in claims if c.show_date is not None]
    if len({c.show_date for c in dated}) < 2:
        return []
    for checked in dated:
        checked.claim.status = "conflicting"
        checked.claim.notes.append("sources give different show dates")
    listing = "; ".join(f"{c.show_date.isoformat()} {_cite(c.claim)}" for c in dated)
    return [f"Conflict — sources give different show dates for {label}: {listing}."]


def mark_tenure_conflicts(
    claims: list[CheckedClaim], resolver: EntityResolver, resolved_ids: list[str], label: str
) -> list[str]:
    """D4/D8: a source crediting a seed designer the seed does not have for this
    target is a conflict. The seed is kept; the claim is marked conflicting."""
    if not resolved_ids:
        return []
    gaps = []
    expected = " & ".join(resolver.directors[i].name for i in resolved_ids if i in resolver.directors)
    for checked in claims:
        credited = [resolver.find_director(name) for name in checked.credited_designers]
        others = [d for d in credited if d is not None and d.director_id not in resolved_ids]
        if others:
            names = " & ".join(d.name for d in others)
            checked.claim.status = "conflicting"
            checked.claim.notes.append(f"tenure data credits {expected}")
            gaps.append(
                f"Conflict — {_cite(checked.claim)} credits {names} with {label}; curated tenure data says "
                f"{expected}. Tenure data is kept."
            )
    return gaps


def seed_freshness(claims: list[CheckedClaim], resolver: EntityResolver) -> list[str]:
    """D4: an appointment or exit newer than the seed's last check, and not in
    the seed, means the seed may be out of date. The seed is never edited."""
    gaps: list[str] = []
    for checked in claims:
        if checked.event is None:
            continue
        person, house, event, when = checked.event
        brand = resolver.find_brand(house) if house else None
        if brand is None or when is None:
            continue
        rows = [t for t in resolver.seed.tenures if t.brand_id == brand.brand_id]
        verified = max([t.last_verified for t in rows] + [brand.last_verified])
        if when <= verified:
            continue
        director = resolver.find_director(person)
        known = director is not None and any(
            director.director_id in t.director_ids
            and (seed_date := (t.start_date if event == "appointed" else t.end_date)) is not None
            and abs((seed_date - when).days) <= SAME_EVENT_DAYS
            for t in rows
        )
        if not known:
            gap = (
                f"Seed may be out of date — {_cite(checked.claim)} reports that {person} was {event} "
                f"({brand.name}, {when.isoformat()}); tenure data was last verified on {verified.isoformat()}."
            )
            if gap not in gaps:
                gaps.append(gap)
    return gaps


# --------------------------------------------------------------------- helpers


def parse_full_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def parse_partial_date(value: str | None) -> date | None:
    """YYYY-MM-DD, YYYY-MM or YYYY; a partial date is taken at its start."""
    if not value:
        return None
    text = value.strip()
    for size, pad in ((10, ""), (7, "-01"), (4, "-01-01")):
        try:
            return date.fromisoformat(text[:size] + pad)
        except ValueError:
            continue
    return None


def _cite(claim: Claim) -> str:
    return "".join(f"[{i}]" for i in claim.source_ids)


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", _fold(text))


def _contains(words: list[str], wanted: list[str]) -> bool:
    """`wanted` appears in `words` as a run of whole words."""
    return any(words[i : i + len(wanted)] == wanted for i in range(len(words) - len(wanted) + 1))
