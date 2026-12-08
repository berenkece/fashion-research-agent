"""Deterministic brand / director / season resolution from seed data (D4, D6).

Nothing here knows about any specific house: every rule is driven by
`data/seed/*.json` (or a fixture with the same shape).
"""

import json
import math
import re
import unicodedata
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from src.models.collection import Brand, BrandLine, BrandTenure, CreativeDirector
from src.models.query import Line, ResearchTarget, SeasonType
from src.models.query import ResolutionOutcome as Outcome
from src.utils.seasons import (
    LINE_SEASON_TYPES,
    default_line,
    season_for_line,
    season_key,
)

SEED_DIR = Path(__file__).resolve().parents[2] / "data" / "seed"


class SeedData(BaseModel):
    brands: list[Brand]
    directors: list[CreativeDirector]
    tenures: list[BrandTenure]
    brand_lines: list[BrandLine]

    @model_validator(mode="after")
    def validate_references(self) -> "SeedData":
        brand_ids = {brand.brand_id for brand in self.brands}
        director_ids = {director.director_id for director in self.directors}
        for tenure in self.tenures:
            if tenure.brand_id not in brand_ids:
                raise ValueError(f"tenure references unknown brand {tenure.brand_id}")
            missing = set(tenure.director_ids) - director_ids
            if missing:
                raise ValueError(f"tenure references unknown directors {sorted(missing)}")
        for row in self.brand_lines:
            if row.brand_id not in brand_ids:
                raise ValueError(f"brand line references unknown brand {row.brand_id}")
        return self


def load_seed(seed_dir: Path = SEED_DIR) -> SeedData:
    def read(name: str) -> list[dict]:
        with (seed_dir / name).open(encoding="utf-8") as file:
            return json.load(file)

    return SeedData(
        brands=read("brands.json"),
        directors=read("directors.json"),
        tenures=read("tenures.json"),
        brand_lines=read("brand_lines.json"),
    )


def load_seed_file(path: Path) -> SeedData:
    """Load a single-file seed (same keys as the seed directory), e.g. a test fixture."""
    with path.open(encoding="utf-8") as file:
        return SeedData(**json.load(file))


class TenureSpan(BaseModel):
    brand_id: str
    director_ids: list[str]
    director_names: list[str]
    role: str
    lines: list[Line]
    year_from: int
    year_to: int | None  # None = ongoing
    source_urls: list[str] = Field(default_factory=list)  # seed rows' sources (D4), for citations


class ResolutionResult(BaseModel):
    outcome: Outcome
    line: Line | None = None
    season_type: SeasonType | None = None
    resolved_director_ids: list[str] = Field(default_factory=list)
    resolved_by_line: dict[Line, list[str]] = Field(default_factory=dict)
    tenures: list[TenureSpan] = Field(default_factory=list)
    resolution_notes: list[str] = Field(default_factory=list)


def _initials_match(wanted: list[str], name: list[str]) -> bool:
    """wanted = initials + surname of name: ["a", "smith"] fits ["anna", "smith"],
    ["m", "g", "rossi"] fits ["maria", "grazia", "rossi"], ["k", "van", "dam"] fits ["kees", "van", "dam"]."""
    for split in range(1, len(name)):
        given, surname = name[:split], name[split:]
        if len(wanted) <= len(surname) or wanted[-len(surname):] != surname:
            continue
        letters = "".join(wanted[: -len(surname)])
        if letters and len(letters) <= len(given) and all(
            len(token) <= 2 for token in wanted[: -len(surname)]
        ) and all(letter == part[0] for letter, part in zip(letters, given, strict=False)):
            return True
    return False


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(stripped.casefold().replace(".", " ").split())


def _month(value: date) -> int:
    return value.year * 12 + value.month


class EntityResolver:
    def __init__(self, seed: SeedData | None = None) -> None:
        self.seed = seed if seed is not None else load_seed()
        self.brands = {brand.brand_id: brand for brand in self.seed.brands}
        self.directors = {director.director_id: director for director in self.seed.directors}

    # ---------------------------------------------------------------- entry

    def resolve(self, target: ResearchTarget) -> ResolutionResult:
        brand_id = None
        if target.brand:
            brand_id = self._brand_id(target.brand)
            if brand_id is None:
                return ResolutionResult(outcome="unknown_in_seed", resolution_notes=["brand not in seed data"])

        director_id = None
        if target.director:
            director_id = self._director_id(target.director)
            if director_id is None:
                return ResolutionResult(outcome="unknown_in_seed", resolution_notes=["director not in seed data"])

        if brand_id is None:
            if director_id is None:
                return ResolutionResult(outcome="unknown_in_seed", resolution_notes=["no brand or director to resolve"])
            return self._resolve_career(director_id)

        if target.season_candidates and target.season_type is None:
            if target.season_year is None:
                return ResolutionResult(outcome="ambiguous", resolution_notes=["season given without a year"])
            return self._resolve_candidates(brand_id, target, director_id)

        if target.season_type is not None:
            if target.season_year is None:
                return ResolutionResult(outcome="ambiguous", resolution_notes=["season given without a year"])
            return self._resolve_season(brand_id, target, director_id)

        if target.year_from is not None or target.year_to is not None:
            return self._resolve_period(brand_id, target.line, target.year_from, target.year_to, director_id)
        if target.season_year is not None:
            # A year without a season is treated as a one-year period.
            return self._resolve_period(brand_id, target.line, target.season_year, target.season_year, director_id)
        return self._resolve_period(brand_id, target.line, None, None, director_id)

    # --------------------------------------------------------------- season

    def _resolve_candidates(self, brand_id: str, target: ResearchTarget, director_id: str | None) -> ResolutionResult:
        """Ambiguous season ("Fall 2027"): resolve every candidate, never pick one."""
        labels = " or ".join(f"{kind.value} {target.season_year}" for kind in target.season_candidates)
        notes = [f"ambiguous season: {labels}; resolved each candidate"]
        ids: list[str] = []
        for kind in target.season_candidates:
            single = target.model_copy(update={"season_type": kind, "season_candidates": []})
            result = self._resolve_season(brand_id, single, director_id)
            names = self._names(result.resolved_director_ids) if result.resolved_director_ids else "no director"
            notes.append(f"{kind.value} {target.season_year} → {names} ({result.outcome})")
            ids.extend(d for d in result.resolved_director_ids if d not in ids)
        return ResolutionResult(outcome="ambiguous", resolved_director_ids=ids, resolution_notes=notes)

    def _resolve_season(self, brand_id: str, target: ResearchTarget, director_id: str | None) -> ResolutionResult:
        year = target.season_year
        requested = SeasonType(target.season_type)
        line_given = target.line is not None
        line = Line(target.line) if line_given else default_line(requested)
        notes: list[str] = []

        # Only plain SS/FW may be mapped onto couture ("couture FW2012");
        # a couture or pre-collection season names its own line.
        plain = requested in LINE_SEASON_TYPES[Line.WOMENSWEAR_RTW]
        season_type = season_for_line(requested, line)
        if season_type is None or (season_type != requested and not plain):
            return ResolutionResult(
                outcome="conflict", line=line, season_type=requested,
                resolution_notes=[f"conflict: {requested.value} is not a {line.value} season"],
            )

        key = season_key(season_type, year)
        if not self._line_active(brand_id, line, key):
            can_fall_back = not line_given and plain
            fallback = self._fallback_line(brand_id, line, requested, year) if can_fall_back else None
            if fallback is None:
                return ResolutionResult(
                    outcome="line_not_active", line=line, season_type=season_type,
                    resolution_notes=[f"{line.value} was not active at {self._name(brand_id)} for {season_type.value} {year}"],
                )
            notes.append(
                f"{line.value} was not active for {season_type.value} {year}; "
                f"resolved {fallback[0].value} ({fallback[1].value} {year}) instead"
            )
            line, season_type = fallback
            key = season_key(season_type, year)

        matches = self._tenures_at(brand_id, line, key)
        label = f"{line.value} {season_type.value} {year}"
        if not matches:
            notes.append(f"no tenure in seed covers {label}")
            return ResolutionResult(outcome="unknown_in_seed", line=line, season_type=season_type, resolution_notes=notes)
        if len(matches) > 1:
            ids = self._unique(director for tenure in matches for director in tenure.director_ids)
            notes.append(f"seed has overlapping tenures for {label}")
            return ResolutionResult(
                outcome="ambiguous", line=line, season_type=season_type,
                resolved_director_ids=ids, resolved_by_line={line: ids}, resolution_notes=notes,
            )

        tenure = matches[0]
        ids = list(tenure.director_ids)
        names = self._names(ids)
        outcome: Outcome = "resolved"
        notes.append(f"{names} ({tenure.role}) inferred from seed tenure for {label}")
        notes.extend(self._boundary_notes(tenure, line, season_type, year))

        if director_id is not None:
            if director_id in ids:
                notes.append(f"named director {self._names([director_id])} is consistent with seed tenure")
            else:
                outcome = "conflict"
                notes.append(f"conflict: seed says {names} led {label}, not {self._names([director_id])}")

        if not line_given:
            other = self._other_lines(brand_id, line, requested, year, ids)
            if other:
                notes.append("other lines that season: " + "; ".join(other))

        return ResolutionResult(
            outcome=outcome, line=line, season_type=season_type,
            resolved_director_ids=ids, resolved_by_line={line: ids},
            tenures=[self._span(tenure, [line], None, None)], resolution_notes=notes,
        )

    def _boundary_notes(self, tenure: BrandTenure, line: Line, season_type: SeasonType, year: int) -> list[str]:
        notes: list[str] = []
        names = self._names(tenure.director_ids)
        previous, following = self._neighbour_seasons(line, season_type, year)
        first, last = self._range(tenure)
        if not first <= season_key(*previous) <= last:
            notes.append(f"first {line.value} collection under {names}")
            before = self._tenures_at(tenure.brand_id, line, season_key(*previous))
            for prior in before:
                ended = f", tenure ended {prior.end_date.isoformat()}" if prior.end_date else ""
                notes.append(f"previous: {self._names(prior.director_ids)} ({prior.role}{ended})")
        if last != math.inf and not first <= season_key(*following) <= last:
            ended = f"; tenure ended {tenure.end_date.isoformat()}" if tenure.end_date else ""
            notes.append(f"last {line.value} collection under {names}{ended}")
        current = (season_type, year)
        if tenure.last_collection_note and tenure.last_collection and (
            tenure.last_collection.season_type, tenure.last_collection.year
        ) == current:
            notes.append(tenure.last_collection_note)
        return notes

    def _fallback_line(
        self, brand_id: str, line: Line, requested: SeasonType, year: int
    ) -> tuple[Line, SeasonType] | None:
        for other in Line:
            if other == line:
                continue
            season_type = season_for_line(requested, other)
            if season_type and self._line_active(brand_id, other, season_key(season_type, year)):
                return other, season_type
        return None

    def _other_lines(
        self, brand_id: str, line: Line, requested: SeasonType, year: int, ids: list[str]
    ) -> list[str]:
        parts = []
        for other in Line:
            season_type = season_for_line(requested, other)
            if other == line or season_type is None:
                continue
            key = season_key(season_type, year)
            if not self._line_active(brand_id, other, key):
                continue
            matches = self._tenures_at(brand_id, other, key)
            other_ids = self._unique(d for tenure in matches for d in tenure.director_ids)
            if other_ids and other_ids != ids:
                parts.append(f"{other.value} ({season_type.value} {year}): {self._names(other_ids)}")
        return parts

    # --------------------------------------------------------------- period

    def _resolve_period(
        self, brand_id: str, line: Line | None, year_from: int | None, year_to: int | None, director_id: str | None
    ) -> ResolutionResult:
        lines = [Line(line)] if line else self._brand_lines(brand_id)
        low = year_from if year_from is not None else -math.inf
        high = year_to if year_to is not None else math.inf
        notes: list[str] = []
        spans: list[TenureSpan] = []
        by_line: dict[Line, list[str]] = {}
        any_active = False

        for current in lines:
            active = self._line_years(brand_id, current, low, high)
            if active is None:
                notes.append(f"{current.value}: line_not_active for the period")
                continue
            any_active = True
            line_low, line_high = active
            line_ids: list[str] = []
            for tenure in self._brand_tenures(brand_id, current):
                if director_id is not None and director_id not in tenure.director_ids:
                    continue
                start = tenure.start_date.year
                end = tenure.end_date.year if tenure.end_date else math.inf
                span_from, span_to = max(line_low, start), min(line_high, end)
                if span_from > span_to:
                    continue
                spans.append(self._span(tenure, [current], span_from, span_to))
                line_ids.extend(d for d in tenure.director_ids if d not in line_ids)
            if line_ids:
                by_line[current] = line_ids
            elif director_id is None:
                notes.append(f"{current.value}: no tenure in seed for {self._period_label(low, high)}")

        spans = self._merge_spans(spans)
        ids = self._unique(d for span in spans for d in span.director_ids)
        notes = [self._span_note(span, with_brand=False) for span in spans] + notes

        if director_id is not None and not spans:
            outcome: Outcome = "conflict"
            notes.append(
                f"conflict: seed has no tenure for {self._names([director_id])} at "
                f"{self._name(brand_id)} in {self._period_label(low, high)}"
            )
        elif spans:
            outcome = "resolved"
        else:
            outcome = "unknown_in_seed" if any_active else "line_not_active"

        return ResolutionResult(
            outcome=outcome, line=line, resolved_director_ids=ids,
            resolved_by_line=by_line, tenures=spans, resolution_notes=notes,
        )

    def _resolve_career(self, director_id: str) -> ResolutionResult:
        spans = self._merge_spans([
            self._span(tenure, list(tenure.lines), None, None)
            for tenure in self.seed.tenures
            if director_id in tenure.director_ids
        ])
        if not spans:
            return ResolutionResult(outcome="unknown_in_seed", resolution_notes=["no tenure in seed for this director"])
        return ResolutionResult(
            outcome="resolved",
            resolved_director_ids=[director_id],
            tenures=spans,
            resolution_notes=[self._span_note(span, with_brand=True) for span in spans],
        )

    # -------------------------------------------------------------- helpers

    def _range(self, tenure: BrandTenure) -> tuple[float, float]:
        if tenure.first_collection:
            first: float = season_key(tenure.first_collection.season_type, tenure.first_collection.year)
        else:
            first = _month(tenure.start_date)
        if tenure.last_collection:
            last: float = season_key(tenure.last_collection.season_type, tenure.last_collection.year)
        elif tenure.end_date:
            last = _month(tenure.end_date)
        else:
            last = math.inf
        return first, last

    def _brand_tenures(self, brand_id: str, line: Line) -> list[BrandTenure]:
        rows = [t for t in self.seed.tenures if t.brand_id == brand_id and line in t.lines]
        return sorted(rows, key=lambda tenure: tenure.start_date)

    def _tenures_at(self, brand_id: str, line: Line, key: int) -> list[BrandTenure]:
        matches = []
        for tenure in self._brand_tenures(brand_id, line):
            first, last = self._range(tenure)
            if first <= key <= last:
                matches.append(tenure)
        return matches

    def _line_rows(self, brand_id: str, line: Line) -> list[BrandLine]:
        return [row for row in self.seed.brand_lines if row.brand_id == brand_id and row.line == line]

    def _line_active(self, brand_id: str, line: Line, key: int) -> bool:
        for row in self._line_rows(brand_id, line):
            start = _month(row.active_from) if row.active_from else -math.inf
            end = _month(row.active_to) if row.active_to else math.inf
            if start <= key <= end:
                return True
        return False

    def _line_years(self, brand_id: str, line: Line, low: float, high: float) -> tuple[float, float] | None:
        """Overlap of the period with the line's lifespan, in years (None = no overlap)."""
        best = None
        for row in self._line_rows(brand_id, line):
            start = max(low, row.active_from.year if row.active_from else -math.inf)
            end = min(high, row.active_to.year if row.active_to else math.inf)
            if start <= end:
                best = (start, end) if best is None else (min(best[0], start), max(best[1], end))
        return best

    def _brand_lines(self, brand_id: str) -> list[Line]:
        present = {row.line for row in self.seed.brand_lines if row.brand_id == brand_id}
        return [line for line in LINE_SEASON_TYPES if line in present]

    @staticmethod
    def _neighbour_seasons(line: Line, season_type: SeasonType, year: int) -> tuple[tuple[SeasonType, int], tuple[SeasonType, int]]:
        seasons = sorted(
            ((kind, y) for y in (year - 1, year, year + 1) for kind in LINE_SEASON_TYPES[line]),
            key=lambda season: season_key(*season),
        )
        index = seasons.index((season_type, year))
        return seasons[index - 1], seasons[index + 1]

    def _span(self, tenure: BrandTenure, lines: list[Line], year_from: float | None, year_to: float | None) -> TenureSpan:
        start = tenure.start_date.year if year_from is None else int(year_from)
        if year_to is None:
            end = tenure.end_date.year if tenure.end_date else None
        else:
            end = None if year_to == math.inf else int(year_to)
        return TenureSpan(
            brand_id=tenure.brand_id, director_ids=list(tenure.director_ids),
            director_names=[self.directors[d].name for d in tenure.director_ids],
            role=tenure.role, lines=lines, year_from=start, year_to=end, source_urls=[tenure.source_url],
        )

    @staticmethod
    def _merge_spans(spans: list[TenureSpan]) -> list[TenureSpan]:
        merged: dict[tuple, TenureSpan] = {}
        for span in spans:
            key = (span.brand_id, tuple(span.director_ids), span.role, span.year_from, span.year_to)
            if key in merged:
                merged[key].lines.extend(line for line in span.lines if line not in merged[key].lines)
                merged[key].source_urls.extend(u for u in span.source_urls if u not in merged[key].source_urls)
            else:
                merged[key] = span.model_copy(deep=True)
        return sorted(merged.values(), key=lambda span: (span.year_from, span.brand_id))

    def _span_note(self, span: TenureSpan, with_brand: bool) -> str:
        years = f"{span.year_from}–{span.year_to if span.year_to is not None else 'present'}"
        lines = ", ".join(line.value for line in span.lines)
        prefix = f"{self._name(span.brand_id)} — " if with_brand else ""
        role = "" if span.role == "creative_director" else f", {span.role}"
        return f"{prefix}{' & '.join(span.director_names)}: {years} ({lines}{role})"

    @staticmethod
    def _period_label(low: float, high: float) -> str:
        start = "start" if low == -math.inf else str(int(low))
        end = "present" if high == math.inf else str(int(high))
        return f"{start}–{end}"

    def dismissals(self, brand_id: str, director_id: str) -> list[BrandTenure]:
        """Tenures the house ended, as the seed note states it (D11: never softened to "left")."""
        return [
            t for t in self.seed.tenures
            if t.brand_id == brand_id and director_id in t.director_ids and t.end_date
            and re.search(r"\bdismissed\b", t.last_collection_note or "", re.IGNORECASE)
        ]

    def find_brand(self, name: str) -> Brand | None:
        brand_id = self._brand_id(name)
        return self.brands[brand_id] if brand_id else None

    def find_director(self, name: str) -> CreativeDirector | None:
        director_id = self._director_id(name)
        return self.directors[director_id] if director_id else None

    def _brand_id(self, brand: str) -> str | None:
        wanted = _normalize(brand)
        for brand_id, row in self.brands.items():
            if wanted in {_normalize(value) for value in [brand_id, *row.all_names()]}:
                return brand_id
        return None

    def _director_id(self, director: str) -> str | None:
        """The name as written first; then without a possessive ending ("Smith's", "Smiths"),
        so a real name ending in s is never cut short."""
        wanted = _normalize(director)
        found = self._match_director(wanted)
        if found is None:
            bare = re.sub(r"(?:['’]s|['’]|s)$", "", wanted)
            if bare and bare != wanted:
                found = self._match_director(bare)
        return found

    def _match_director(self, wanted: str) -> str | None:
        for director_id, row in self.directors.items():
            if wanted in {_normalize(value) for value in [director_id, row.name, *row.aliases]}:
                return director_id
        surname = [d for d, row in self.directors.items() if _normalize(row.name).split()[-1] == wanted]
        if len(surname) == 1:
            return surname[0]
        # Initials + surname ("A Smith", "A. Smith", "M G Rossi", "K Van Dam"), only when one
        # designer fits: never a guess between two.
        initials = [d for d, row in self.directors.items() if _initials_match(wanted.split(), _normalize(row.name).split())]
        return initials[0] if len(initials) == 1 else None

    def _name(self, brand_id: str) -> str:
        return self.brands[brand_id].name

    def _names(self, ids: list[str]) -> str:
        return " & ".join(self.directors[director_id].name for director_id in ids)

    @staticmethod
    def _unique(values) -> list[str]:
        seen: list[str] = []
        for value in values:
            if value not in seen:
                seen.append(value)
        return seen
