"""fashion_analysis (D7, M5): from validated evidence to report-ready claims.

1. Seed facts: tenure data for each target (D4, deterministic, cited to the seed rows' sources).
2. Claims: per task, MODEL_FAST extracts claims from the task's counted sources (D8),
   then ClaimChecker drops unsourced or D11-breaking claims and sets each status.
3. Cross-claim checks: show-date conflicts, disagreement with seed tenures, seed freshness.
4. Grouping: period reports split claims by tenure, comparisons by target (D6, D11).
5. Interpretation: MODEL_SMART writes the "Analysis (AI interpretation)" paragraphs,
   based only on the kept claims.

Every LLM failure is reported in errors; seed facts and checks still come back.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, time

from src.agents.claims import (
    CheckedClaim,
    ClaimChecker,
    drop_other_designers_collections,
    drop_softened_dismissals,
    extract_claims,
    extraction_input,
    mark_show_date_conflicts,
    mark_tenure_conflicts,
    named_collections,
    seed_freshness,
)
from src.llm.client import LLMError, StructuredLLM
from src.models.analysis import (
    AnalysisDraft,
    AnalysisResult,
    CareerEvent,
    SectionedClaim,
)
from src.models.collection import Claim, Source
from src.models.query import (
    Line,
    ResearchIntent,
    ResearchQuery,
    ResearchTarget,
    SeasonType,
)
from src.models.research import EvidenceItem, ResearchPlan, SearchTask
from src.reports.registry import ReportSpec, get_report_spec
from src.resolvers.entity_resolver import EntityResolver, ResolutionResult, TenureSpan
from src.utils.seasons import season_key
from src.utils.source_utils import SourceClassifier, url_key

ACROSS_PERIOD = "Across the period"
SEASON_LABEL = {
    SeasonType.SS: "Spring/Summer",
    SeasonType.FW: "Fall/Winter",
    SeasonType.PRE_FALL: "Pre-Fall",
    SeasonType.RESORT: "Resort",
    SeasonType.COUTURE_SS: "Haute Couture Spring/Summer",
    SeasonType.COUTURE_FW: "Haute Couture Fall/Winter",
}
LINE_LABEL = {
    Line.WOMENSWEAR_RTW: "womenswear ready-to-wear",
    Line.MENSWEAR: "menswear",
    Line.COUTURE: "haute couture",
    Line.PRE_COLLECTION: "pre-collections",
}
# Readable words for the codes in resolver notes ("womenswear_rtw FW 2011").
_CODE_WORDS = {
    **{line.value: label for line, label in LINE_LABEL.items()},
    "COUTURE_SS": "Couture SS", "COUTURE_FW": "Couture FW", "PRE_FALL": "Pre-Fall", "RESORT": "Resort",
    "creative_director": "creative director",
}
_CODES = re.compile(r"(?<!\w)(" + "|".join(sorted(map(re.escape, _CODE_WORDS), key=len, reverse=True)) + r")(?!\w)")
# How a view is marked in the prompts: whose view it is.
VIEW_LABEL = {"house": "house framing", "critic": "critic's view", "designer": "designer's own view"}
UNEVEN_RATIO = 3  # D11: say so when one group has >= 3x the sources of another
_INLINE_SOURCE = re.compile(r"\s*\(source:\s*(\S+?)\)\.?\s*$")
# Resolver notes that describe missing or contradictory data, not facts (D6 outcomes).
_GAP_NOTE_MARKERS = ("conflict", "ambiguous", "not active", "line_not_active", "no tenure in seed",
                     "overlapping", "unknown_in_seed")

ANALYSIS_INSTRUCTIONS = """\
You write the "Analysis (AI interpretation)" parts of a fashion research report.
Base every paragraph only on the claims listed and cite the claim ids you used.
Do not add facts, dates, names or events that are not in the claims.

Rules:
- Say what defines the work and where it stands in fashion: what it brought or changed, what it is known
  for, how it is read. Not a career summary.
- Only the analysis sections listed. One paragraph per section, or one per group when groups are listed.
  Never blend groups: each group is a different designer's tenure or a different compared side.
- 2-4 sentences, analytical and neutral, in your own words. No quotations.
- Claims marked "house framing" are the house describing its own work: do not present them as independent judgement.
  Claims marked "designer's own view" are what the designer says about the work: attribute them to the designer.
  A fact missing from a house's own site is not evidence that it did not happen.
- Write for a reader of the report, about the work. Never mention "the claims", "the sources provided", claim
  status or how many sources there are: the report already marks how well each fact is sourced.
  Only when one group has far less coverage than another, say so in one short clause.
- People: professional career facts only. No reasons for career exits, allegations, legal matters or quotes.
"""


@dataclass
class Models:
    fast: str | None  # claim extraction (D3)
    smart: str | None  # interpretation (D3)
    temperature: float | None


def run_analysis(
    query: ResearchQuery,
    resolutions: list[ResolutionResult],
    plan: ResearchPlan | None,
    evidence: list[EvidenceItem],
    resolver: EntityResolver,
    classifier: SourceClassifier,
    llm: StructuredLLM,
    models: Models,
) -> tuple[AnalysisResult, list[str]]:
    return _Analyst(query, resolutions, plan, evidence, resolver, classifier, llm, models).run()


class _Analyst:
    def __init__(self, query, resolutions, plan, evidence, resolver, classifier, llm, models) -> None:
        self.query: ResearchQuery = query
        self.resolutions: list[ResolutionResult] = resolutions
        self.plan: ResearchPlan | None = plan
        self.evidence: list[EvidenceItem] = evidence
        self.resolver: EntityResolver = resolver
        self.classifier: SourceClassifier = classifier
        self.llm: StructuredLLM = llm
        self.models: Models = models
        self.spec: ReportSpec = get_report_spec(query.intent)
        self.sources: dict[str, Source] = {item.source.source_id: item.source for item in evidence}
        self.result = AnalysisResult()
        self.errors: list[str] = []
        self._next_id = 1 + max((int(i[1:]) for i in self.sources if i[1:].isdigit()), default=0)
        self._ids_by_url = {url_key(s.url): s.source_id for s in self.sources.values()}

    def run(self) -> tuple[AnalysisResult, list[str]]:
        for index, target in enumerate(self.query.targets):
            resolution = self.resolutions[index] if index < len(self.resolutions) else None
            self._seed_facts(index, target, resolution)
            self._announced(target)
        checked = self._extract_all()
        self._group_and_store(checked)
        self._uneven_evidence()
        self._interpret()
        return self.result, self.errors

    # ------------------------------------------------------------ 1. seed facts

    def _seed_facts(self, index: int, target: ResearchTarget, resolution: ResolutionResult | None) -> None:
        label = describe_target(target)
        if resolution is None:
            return
        if resolution.outcome != "resolved":
            self.result.gaps.append(f"{label}: tenure data outcome is {resolution.outcome.replace('_', ' ')}.")
        section = self.spec.tenure_section or self.spec.overview_section
        group = label if self.spec.split_by == "target" else None
        for note in resolution.resolution_notes:
            match = _INLINE_SOURCE.search(note)
            text = _INLINE_SOURCE.sub("", note).rstrip(" .;") if match else note
            if any(marker in text.casefold() for marker in _GAP_NOTE_MARKERS):
                self.result.gaps.append(f"{label}: {humanize(text)}.")
                continue
            urls = [match.group(1)] if match else _span_urls(resolution.tenures, text)
            ids = [self._seed_source(url) for url in urls]
            if not ids or section is None:
                continue
            claim = Claim(text=_sentence(humanize(text)), kind="fact", source_ids=ids, status="verified", origin="seed")
            self._store(SectionedClaim(claim_id="", section=section, group=group, claim=claim))
        if section and target.director and not target.season_type:
            self._seed_dismissals(resolution, section, group)

    def _seed_dismissals(self, resolution: ResolutionResult, section: str, group: str | None) -> None:
        """D11: an exit by dismissal is stated as the seed states it: the verb and the date, no cause."""
        for brand_id, director_id in _unique((s.brand_id, d) for s in resolution.tenures for d in s.director_ids):
            for tenure in self.resolver.dismissals(brand_id, director_id):
                note = tenure.last_collection_note or ""
                source = _INLINE_SOURCE.search(note)
                ids = [self._seed_source(source.group(1) if source else tenure.source_url)]
                claim = Claim(text=_sentence(_INLINE_SOURCE.sub("", note).split(";")[0].strip()), kind="fact",
                              source_ids=ids, status="verified", origin="seed")
                event = CareerEvent(person=self.resolver.directors[director_id].name,
                                    house=self.resolver.brands[brand_id].name, event="dismissed", when=tenure.end_date)
                self._store(SectionedClaim(claim_id="", section=section, group=group, claim=claim, career_event=event))

    def _seed_source(self, url: str) -> str:
        key = url_key(url)
        if key in self._ids_by_url:
            return self._ids_by_url[key]
        source_id = f"S{self._next_id}"
        self._next_id += 1
        found = self.classifier.classify(url)
        source = Source(
            source_id=source_id, title="Curated tenure data source", publisher=found.publisher,
            url=url, source_type="seed", tier=found.tier or 3, retrieved_at=_seed_time(self.resolver),
        )
        self._ids_by_url[key] = source_id
        self.sources[source_id] = source
        self.result.seed_sources.append(source)
        return source_id

    def _announced(self, target: ResearchTarget) -> None:
        """D1: a season shown after as_of_date is announced, not shown."""
        seasons = [target.season_type] if target.season_type else list(target.season_candidates)
        if not seasons or not target.season_year:
            return
        as_of = self.query.as_of_date
        now = as_of.year * 12 + as_of.month
        upcoming = [s for s in seasons if season_key(s, target.season_year) > now]
        if upcoming:
            names = " or ".join(f"{SEASON_LABEL[s]} {target.season_year}" for s in upcoming)
            house = f"{target.brand} " if target.brand else ""
            self.result.notices.append(
                f"{house}{names} is not shown yet as of {as_of.isoformat()}: it is an announced collection. "
                "No looks or reviews exist yet; this report covers the announcement and context."
            )

    # ------------------------------------------------------ 2-3. claims + checks

    def _extract_all(self) -> list[CheckedClaim]:
        if self.plan is None or not self.plan.tasks:
            return []
        checker = ClaimChecker(
            sources=self.sources,
            contents={item.source.source_id: item.content for item in self.evidence},
            sections=self.spec.content_sections(),
            default_section=self.spec.overview_section or self.spec.content_sections()[0],
        )
        kept: list[CheckedClaim] = []
        for task in self.plan.tasks:
            items = [item for item in self.evidence if item.counts_for(task.task_id)]
            if not items:
                continue
            if not self.models.fast:
                self.errors.append("fashion_analysis: MODEL_FAST is not set; claims were not extracted")
                break
            target = self._target(task)
            resolution = self._resolution(task)
            prompt = extraction_input(
                task, task.description, list(resolution.resolution_notes) if resolution else [],
                self.spec.section_guides, items, self.query.as_of_date, self._named_collections(task, target, items),
            )
            try:
                drafts = extract_claims(self.llm, model=self.models.fast,
                                        temperature=self.models.temperature, user_input=prompt)
            except LLMError as exc:
                self.errors.append(f"fashion_analysis: claim extraction failed for {task.task_id}: {exc}")
                continue
            allowed = {item.source.source_id for item in items}
            task_claims = [c for d in drafts if (c := checker.check(d, task.task_id, allowed)) is not None]
            if task.kind != "collection":  # collection reports flag a conflict instead (D4)
                ids = self._designer_ids(target) if target and target.director else set()
                task_claims, dropped = drop_other_designers_collections(
                    task_claims, self.resolver, ids, self.query.as_of_date)
                checker.dropped += dropped
            task_claims, dropped = drop_softened_dismissals(task_claims, self.resolver)
            checker.dropped += dropped
            self._cross_checks(task, target, task_claims)
            kept += task_claims
        self.result.dropped += checker.dropped
        self.result.gaps += checker.conflicts
        self.result.gaps += seed_freshness(kept, self.resolver)
        return kept

    def _named_collections(self, task: SearchTask, target: ResearchTarget | None, items: list[EvidenceItem]) -> list[str]:
        if "Key collections" not in self.spec.section_guides:
            return []
        resolution = self._resolution(task)
        houses = _unique([*([target.brand] if target and target.brand else []),
                          *(self.resolver.brands[s.brand_id].name for s in (resolution.tenures if resolution else []))])
        ids = self._designer_ids(target) if task.kind in ("person", "brand_director_era") else set()
        return named_collections(items, self.resolver, ids, houses, self.query.as_of_date, task.year_from, task.year_to)

    def _designer_ids(self, target: ResearchTarget | None) -> set[str]:
        director = self.resolver.find_director(target.director) if target and target.director else None
        return {director.director_id} if director else set(target.resolved_director_ids if target else [])

    def _cross_checks(self, task: SearchTask, target: ResearchTarget | None, claims: list[CheckedClaim]) -> None:
        if task.kind != "collection":
            return
        self.result.gaps += mark_show_date_conflicts(claims, task.description)
        ids = target.resolved_director_ids if target else []
        self.result.gaps += mark_tenure_conflicts(claims, self.resolver, ids, task.description)

    # --------------------------------------------------------------- 4. grouping

    def _group_and_store(self, checked: list[CheckedClaim]) -> None:
        for item in checked:
            group = self._group_for(item)
            event = None
            if item.event is not None:
                person, house, kind, when = item.event
                event = CareerEvent(person=person, house=house, event=kind, when=when)
            self._store(SectionedClaim(claim_id="", section=item.section, group=group, task_id=item.task_id,
                                       designers=item.designers, claim=item.claim, show_date=item.show_date,
                                       venue=item.venue, career_event=event, collection_house=item.collection[0],
                                       collection_season=item.collection[1]))

    def _group_for(self, item: CheckedClaim) -> str | None:
        task = next((t for t in self.plan.tasks if t.task_id == item.task_id), None) if self.plan else None
        if self.spec.split_by == "target" and task is not None and task.target_index is not None:
            return describe_target(self.query.targets[task.target_index])
        if self.spec.split_by != "tenure" or task is None:
            return None
        groups = self._tenure_groups(task)
        if len(groups) < 2:
            return None
        ids = {d.director_id for name in item.designers if (d := self.resolver.find_director(name))}
        matching = [label for label, director_ids in groups if ids & set(director_ids)]
        return matching[0] if len(matching) == 1 else ACROSS_PERIOD

    def _tenure_groups(self, task: SearchTask) -> list[tuple[str, list[str]]]:
        """One group per director set in the task's resolution (D6: split by director)."""
        resolution = self._resolution(task)
        return tenure_groups(resolution.tenures if resolution else [])

    def _store(self, claim: SectionedClaim) -> None:
        number = len(self.result.claims) + 1
        self.result.claims.append(claim.model_copy(update={"claim_id": f"C{number}"}))

    def _uneven_evidence(self) -> None:
        """D11: when evidence is uneven between groups, the report says so."""
        counts: dict[str, set[str]] = {}
        for item in self.result.claims:
            if item.group and item.group != ACROSS_PERIOD and item.claim.origin == "web":
                counts.setdefault(item.group, set()).update(item.claim.source_ids)
        if self.spec.split_by == "target":
            for target in self.query.targets:
                counts.setdefault(describe_target(target), set())
        if len(counts) < 2:
            return
        sizes = {group: len(ids) for group, ids in counts.items()}
        low, high = min(sizes.values()), max(sizes.values())
        if high >= UNEVEN_RATIO and high >= UNEVEN_RATIO * max(low, 1):
            listing = "; ".join(f"{group}: {size} source(s)" for group, size in sizes.items())
            self.result.gaps.append(f"Evidence is uneven between {'targets' if self.spec.split_by == 'target' else 'tenures'} — {listing}.")

    # ----------------------------------------------------------- 5. interpretation

    def _interpret(self) -> None:
        web = [c for c in self.result.claims if c.claim.origin == "web"]
        if not self.spec.analysis_sections:
            return
        if not web:
            self.result.gaps.append("No analysis: there are no sourced claims to interpret.")
            return
        if not self.models.smart:
            self.errors.append("fashion_analysis: MODEL_SMART is not set; no AI interpretation")
            return
        groups = _unique(c.group for c in self.result.claims if c.group)
        prompt = self._analysis_input(groups)
        try:
            draft = self.llm.parse(model=self.models.smart, instructions=ANALYSIS_INSTRUCTIONS, user_input=prompt,
                                   schema=AnalysisDraft, temperature=self.models.temperature)
        except LLMError as exc:
            self.errors.append(f"fashion_analysis: interpretation failed: {exc}")
            return
        by_id = {c.claim_id: c for c in self.result.claims}
        checker = ClaimChecker(sources=self.sources, contents={}, sections=self.spec.analysis_sections,
                               default_section=self.spec.analysis_sections[0])
        for paragraph in draft.paragraphs:
            basis = [by_id[i] for i in dict.fromkeys(paragraph.claim_ids) if i in by_id]
            if paragraph.section not in self.spec.analysis_sections or not basis:
                self.result.dropped.append(f"interpretation without a valid section or claims: {paragraph.text[:80]}")
                continue
            source_ids = _unique(s for c in basis for s in c.claim.source_ids)
            reason = checker.content_violation(paragraph.text, [])
            if reason:
                self.result.dropped.append(f"interpretation: {reason}")
                continue
            group = paragraph.group if paragraph.group in groups else None
            claim = Claim(text=paragraph.text.strip(), kind="interpretation", source_ids=source_ids,
                          status="unverified", origin="ai")
            number = len(self.result.interpretations) + 1
            self.result.interpretations.append(
                SectionedClaim(claim_id=f"A{number}", section=paragraph.section, group=group, claim=claim)
            )

    def _analysis_input(self, groups: list[str]) -> str:
        lines = [f"Report: {self.spec.intent.value} — {report_subject(self.query)}",
                 f"As of: {self.query.as_of_date.isoformat()}",
                 "Analysis sections: " + ", ".join(self.spec.analysis_sections)]
        if groups:
            lines.append("Groups: " + "; ".join(groups))
        lines.append("Claims:")
        for item in self.result.claims:
            claim = item.claim
            framing = VIEW_LABEL.get(claim.attribution or "", claim.kind)
            where = f"{item.section}{' | ' + item.group if item.group else ''}"
            status = "tenure data" if claim.origin == "seed" else claim.status
            lines.append(f"{item.claim_id} [{where}] ({framing}, {status}) {claim.text}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ helpers

    def _target(self, task: SearchTask) -> ResearchTarget | None:
        if task.target_index is None or task.target_index >= len(self.query.targets):
            return None
        return self.query.targets[task.target_index]

    def _resolution(self, task: SearchTask) -> ResolutionResult | None:
        if task.target_index is None or task.target_index >= len(self.resolutions):
            return None
        return self.resolutions[task.target_index]


# ---------------------------------------------------------------- shared helpers


def tenure_groups(spans: list[TenureSpan]) -> list[tuple[str, list[str]]]:
    """(label, director_ids) per director set, in tenure order: "Name (1990–1996)"."""
    merged: dict[tuple[str, ...], list[TenureSpan]] = {}
    for span in spans:
        merged.setdefault(tuple(span.director_ids), []).append(span)
    groups = []
    for ids, rows in merged.items():
        start = min(s.year_from for s in rows)
        ends = [s.year_to for s in rows]
        end = "present" if None in ends else str(max(e for e in ends if e is not None))
        groups.append((f"{' & '.join(rows[0].director_names)} ({start}–{end})", list(ids)))
    return groups


def describe_target(target: ResearchTarget) -> str:
    season = ""
    if target.season_type:
        season = f"{SEASON_LABEL[target.season_type]} {target.season_year}"
    elif target.season_candidates:
        season = " or ".join(f"{SEASON_LABEL[kind]} {target.season_year}" for kind in target.season_candidates)
    period = ""
    if target.year_from or target.year_to:
        period = f"{target.year_from or '…'}–{target.year_to or 'present'}"
    line = LINE_LABEL[target.line] if target.line else ""
    parts = [target.brand, target.director, season, period, line, target.collection_name]
    return " · ".join(part for part in parts if part) or "(no target)"


def report_subject(query: ResearchQuery) -> str:
    if query.intent == ResearchIntent.GENERAL_TOPIC:
        context = query.season_context
        suffix = f" ({context.season_type.value} {context.year})" if context else ""
        return f"{query.topic or query.raw_query}{suffix}"
    return " vs ".join(describe_target(t) for t in query.targets) or query.raw_query


def humanize(text: str) -> str:
    """Resolver codes to words: "womenswear_rtw" -> "womenswear ready-to-wear"."""
    return _CODES.sub(lambda match: _CODE_WORDS[match.group(1)], text)


def _span_urls(spans: list[TenureSpan], note: str) -> list[str]:
    """Seed sources for a note: the spans whose designers it names, else all spans."""
    named = [s for s in spans if all(name in note for name in s.director_names)]
    return _unique(url for span in (named or spans) for url in span.source_urls)


def _seed_time(resolver: EntityResolver) -> datetime:
    latest = max([t.last_verified for t in resolver.seed.tenures], default=None)
    return datetime.combine(latest, time(), tzinfo=UTC) if latest else datetime.now(UTC)


def _sentence(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


def _unique(values) -> list:
    seen: list = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen
