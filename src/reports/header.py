"""Report header (M7.5): what the first page of a report shows, per intent.

Deterministic and sourced: identity comes from the query and tenure data (D4);
venue, show date and career events come only from claims that state them. A
field with no data is left empty, and the PDF leaves it out.
"""

import re
from datetime import date

from src.agents.fashion_analyst import (
    LINE_LABEL,
    SEASON_LABEL,
    describe_target,
    tenure_groups,
)
from src.models.analysis import AnalysisResult, SectionedClaim
from src.models.query import ResearchIntent, ResearchQuery, ResearchTarget
from src.models.report import (
    KeyFact,
    ReportHeader,
    SideHeader,
    TenureBand,
    TimelineEntry,
)
from src.resolvers.entity_resolver import ResolutionResult, TenureSpan
from src.utils.seasons import season_key

INTENT_LABEL = {
    ResearchIntent.COLLECTION: "Collection report",
    ResearchIntent.PERSON_PROFILE: "Person profile",
    ResearchIntent.BRAND_PERIOD: "Brand in a period",
    ResearchIntent.BRAND_DIRECTOR_ERA: "House under a designer",
    ResearchIntent.BRAND_OVERVIEW: "House overview",
    ResearchIntent.GENERAL_TOPIC: "General topic",
    ResearchIntent.COMPARISON: "Comparison",
}
UNEVEN_RATIO = 3
MAX_TIMELINE = 10
_STATUS_RANK = {"verified": 0, "single_source": 1, "unverified": 2}
_ROLE = {"creative_director": "creative director", "interim": "interim", "studio": "studio"}
_EVENT_TEXT = {"appointed": "Joined {house}", "dismissed": "Dismissed by {house}", "left": "Left {house}"}


def build_header(
    query: ResearchQuery,
    resolutions: list[ResolutionResult],
    analysis: AnalysisResult,
    brand_names: dict[str, str],
) -> ReportHeader:
    builder = _HeaderBuilder(query, resolutions, analysis, brand_names)
    return builder.build()


class _HeaderBuilder:
    def __init__(self, query, resolutions, analysis, brand_names) -> None:
        self.query: ResearchQuery = query
        self.resolutions: list[ResolutionResult] = resolutions
        self.analysis: AnalysisResult = analysis
        self.brand_names: dict[str, str] = brand_names
        self.as_of: date = query.as_of_date

    def build(self) -> ReportHeader:
        header = ReportHeader(kind_label=INTENT_LABEL[self.query.intent], headline=self._headline())
        method = getattr(self, f"_{self.query.intent.value}")
        method(header)
        return header

    def _headline(self) -> str:
        if self.query.intent == ResearchIntent.GENERAL_TOPIC:
            return self.query.topic or self.query.raw_query
        if self.query.intent == ResearchIntent.COMPARISON:
            return " vs ".join(describe_target(t) for t in self.query.targets)
        target = self.query.targets[0]
        if self.query.intent in (ResearchIntent.PERSON_PROFILE, ResearchIntent.BRAND_DIRECTOR_ERA):
            return target.director or target.brand or self.query.raw_query
        return target.brand or target.director or self.query.raw_query

    # ------------------------------------------------------------------ intents

    def _collection(self, header: ReportHeader) -> None:
        target, resolution = self._first()
        seasons = [target.season_type] if target.season_type else list(target.season_candidates)
        if seasons and target.season_year:
            header.subtitle = " or ".join(f"{SEASON_LABEL[s]} {target.season_year}" for s in seasons)
            now = self.as_of.year * 12 + self.as_of.month
            if all(season_key(s, target.season_year) > now for s in seasons):
                header.status = "announced"
                header.status_note = "Not yet shown — no looks, no reviews"
        if target.brand:
            header.key_facts.append(KeyFact(label="House", value=target.brand))
        line = (resolution.line if resolution else None) or target.line
        if line:
            header.key_facts.append(KeyFact(label="Line", value=_cap(LINE_LABEL[line])))
        names = _names(resolution) or ([target.director] if target.director else [])
        if names:
            header.key_facts.append(KeyFact(label="Creative director", value=" & ".join(names)))
        header.key_facts += self._show_facts(0)

    def _person_profile(self, header: ReportHeader) -> None:
        target, resolution = self._first()
        name = target.director or ""
        spans = resolution.tenures if resolution else []
        entries = [
            (span.year_from, 0, TimelineEntry(when=_years(span.year_from, span.year_to),
                                              text=f"{self.brand_names.get(span.brand_id, span.brand_id)} · "
                                                   f"{_ROLE.get(span.role, span.role)}"))
            for span in spans
        ]
        seed_starts = {(self.brand_names.get(s.brand_id, "").casefold(), s.year_from) for s in spans}
        seed_houses = _unique(self.brand_names.get(s.brand_id, s.brand_id) for s in spans)
        web_houses: list[tuple[int, str]] = []
        for item in self.analysis.claims:
            event = item.career_event
            if event is None or event.when is None or not event.house or not _same_person(event.person, name):
                continue
            house = _known_house(event.house, seed_houses)
            if event.event == "appointed" and (house.casefold(), event.when.year) in seed_starts:
                continue  # already a tenure from the seed
            web_houses.append((event.when.year, house))
            text = _EVENT_TEXT[event.event].format(house=house)
            entries.append((event.when.year, 1, TimelineEntry(
                when=str(event.when.year), text=text, highlight=event.event == "dismissed",
                source_ids=list(item.claim.source_ids))))
        seen: set[tuple[str, str]] = set()
        for _, _, entry in sorted(entries, key=lambda e: (e[0], e[1])):
            if (entry.when, entry.text) not in seen and len(header.timeline) < MAX_TIMELINE:
                seen.add((entry.when, entry.text))
                header.timeline.append(entry)
        houses = [(s.year_from, self.brand_names.get(s.brand_id, s.brand_id)) for s in spans] + web_houses
        header.context_label = "Houses covered"
        header.context_values = _unique(house for _, house in sorted(houses, key=lambda h: h[0]))

    def _brand_period(self, header: ReportHeader) -> None:
        target, resolution = self._first()
        header.subtitle = _short_period(target.year_from, target.year_to)
        header.tenures = self._bands(resolution)

    def _brand_director_era(self, header: ReportHeader) -> None:
        target, resolution = self._first()
        bands = self._bands(resolution)
        header.tenures = bands
        if target.brand:
            years = f" {bands[0].years}" if len(bands) == 1 else ""
            header.subtitle = f"at {target.brand}{years}"

    def _brand_overview(self, header: ReportHeader) -> None:
        """One cell per stint, in order: a designer who returns gets two cells (the gap stays visible)."""
        _, resolution = self._first()
        for names, start, end in _stints(resolution.tenures if resolution else []):
            header.timeline.append(TimelineEntry(when=_years(start, end), text=names, highlight=end is None))

    def _general_topic(self, header: ReportHeader) -> None:
        context = self.query.season_context
        if context:
            header.context_label = "“This season” resolved as"
            header.context_values = [f"{SEASON_LABEL[context.season_type]} {context.year}"]

    def _comparison(self, header: ReportHeader) -> None:
        for index, target in enumerate(self.query.targets):
            resolution = self.resolutions[index] if index < len(self.resolutions) else None
            spans = resolution.tenures if resolution else []
            period, years = "", None
            if spans and not target.season_type:
                start = min(s.year_from for s in spans)
                end_year = max((s.year_to for s in spans if s.year_to is not None), default=None)
                ongoing = any(s.year_to is None for s in spans)
                now = self.as_of.year + self.as_of.month / 12
                # Time actually in the role: the union of the spans, so a gap between two stints is not counted.
                years = max(_covered_years([(s.year_from, s.year_to if s.year_to is not None else now)
                                            for s in spans]), 0.5)
                period = f"{target.brand + ' ' if target.brand else ''}{start}–{'' if ongoing else end_year}"
            elif target.season_type:
                period = f"{target.brand or ''} {SEASON_LABEL[target.season_type]} {target.season_year}".strip()
            headline = target.director.split()[-1] if target.director else (target.brand or "")
            header.sides.append(SideHeader(label=describe_target(target), headline=headline, period=period,
                                           years=round(years, 1) if years else None))
        if len({side.headline for side in header.sides}) < len(header.sides):
            targets = self.query.targets
            same_person = len({t.director for t in targets}) == 1 and len({t.brand for t in targets}) == len(targets)
            for side, target in zip(header.sides, targets, strict=True):
                if same_person and target.brand:
                    side.headline = target.brand  # one designer at two houses: the houses are the sides
                else:
                    side.headline = target.director or target.brand or side.headline  # same surname: full names
        lengths = [s.years for s in header.sides if s.years]
        header.uneven = len(lengths) >= 2 and max(lengths) >= UNEVEN_RATIO * min(lengths)

    # ------------------------------------------------------------------ helpers

    def _first(self) -> tuple[ResearchTarget, ResolutionResult | None]:
        target = self.query.targets[0]
        return target, self.resolutions[0] if self.resolutions else None

    def _bands(self, resolution: ResolutionResult | None) -> list[TenureBand]:
        spans = resolution.tenures if resolution else []
        bands = []
        for label, ids in tenure_groups(spans):
            names = label.rsplit(" (", 1)[0]
            rows = [s for s in spans if s.director_ids == ids]
            start = min(s.year_from for s in rows)
            ends = [s.year_to for s in rows]
            end = self.as_of.year if None in ends else max(e for e in ends if e is not None)
            lines = _unique(_cap(LINE_LABEL[line]) for s in rows for line in s.lines)
            bands.append(TenureBand(label=names, years=_years(start, None if None in ends else end),
                                    year_from=start, year_to=end, lines=lines))
        return bands

    def _show_facts(self, target_index: int) -> list[KeyFact]:
        """Venue and show date, only when a non-conflicting claim states them (best status first)."""
        claims = [c for c in self.analysis.claims
                  if c.claim.origin == "web" and c.claim.status != "conflicting" and self._for_target(c, target_index)]
        venue = _best(c for c in claims if c.venue)
        when = _best(c for c in claims if c.show_date)
        parts = [venue.venue if venue else None, _day(when.show_date) if when else None]
        if not any(parts):
            return []
        label = " · ".join(name for name, part in (("Venue", parts[0]), ("Date", parts[1])) if part)
        ids = _unique(i for c in (venue, when) if c for i in c.claim.source_ids)
        return [KeyFact(label=label, value=" · ".join(p for p in parts if p), source_ids=ids)]

    def _for_target(self, item: SectionedClaim, target_index: int) -> bool:
        if self.query.intent != ResearchIntent.COMPARISON:
            return True
        return item.group == describe_target(self.query.targets[target_index])


def _known_house(name: str, houses: list[str]) -> str:
    """A source's longer name for a house in the tenure data ("Maison Test Couture") -> that house."""
    return next((h for h in houses if re.search(rf"(?<!\w){re.escape(h)}(?!\w)", name, re.IGNORECASE)), name)


def _covered_years(intervals: list[tuple[float, float]]) -> float:
    total, current = 0.0, None
    for start, end in sorted(intervals):
        if current is None or start > current[1]:
            if current:
                total += current[1] - current[0]
            current = [start, end]
        else:
            current[1] = max(current[1], end)
    return total + (current[1] - current[0] if current else 0.0)


def _best(items) -> SectionedClaim | None:
    ranked = sorted(items, key=lambda c: _STATUS_RANK.get(c.claim.status, 9))
    return ranked[0] if ranked else None


def _names(resolution: ResolutionResult | None) -> list[str]:
    spans: list[TenureSpan] = resolution.tenures if resolution else []
    return _unique(name for span in spans for name in span.director_names)


def _same_person(name: str, target: str) -> bool:
    """"Galliano" or "John Galliano" match "John Galliano"; another person sharing the surname does not."""
    named, wanted = set(name.casefold().split()), set(target.casefold().split())
    return bool(named) and named <= wanted


def _stints(spans: list[TenureSpan]) -> list[tuple[str, int, int | None]]:
    """(names, start, end) per continuous stint of a director set; lines are merged."""
    stints: list[tuple[str, int, int | None]] = []
    for label, ids in tenure_groups(spans):
        names = label.rsplit(" (", 1)[0]
        rows = sorted((s.year_from, s.year_to) for s in spans if s.director_ids == ids)
        current: list | None = None
        for start, end in rows:
            if current and (current[1] is None or start <= current[1]):
                current[1] = None if end is None or current[1] is None else max(current[1], end)
            else:
                if current:
                    stints.append((names, current[0], current[1]))
                current = [start, end]
        if current:
            stints.append((names, current[0], current[1]))
    return sorted(stints, key=lambda stint: stint[1])


def _years(start: int, end: int | None) -> str:
    return f"{start}–{end if end is not None else 'present'}" if end != start else str(start)


def _short_period(start: int | None, end: int | None) -> str | None:
    if start and end and start // 100 == end // 100 and end != start:
        return f"{start}–{end % 100:02d}"
    if start and end:
        return _years(start, end)
    if start:
        return f"{start}–present"
    return f"until {end}" if end else None


def _day(value: date | None) -> str:
    return f"{value.day} {value.strftime('%b %Y')}" if value else ""


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _unique(values) -> list:
    seen: list = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return seen
