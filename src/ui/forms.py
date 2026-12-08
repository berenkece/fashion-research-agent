"""Guided research form (M8): build a structured ResearchQuery from choices.

Options come from the seed (houses, their designers, the years their tenure data
covers), so adding a house to the seed adds it here with no code change. A form
query needs no LLM parsing: it goes straight to the resolver.
"""

from dataclasses import dataclass, field
from datetime import date

from pydantic import ValidationError

from src.models.query import (
    Line,
    ResearchIntent,
    ResearchQuery,
    ResearchTarget,
    SeasonRef,
    SeasonType,
)
from src.resolvers.entity_resolver import EntityResolver
from src.utils.seasons import relative_season

# No comparison here (user, 2026-12-08): the app goes by designer, house and collection. A free
# question that asks for a comparison still gets one.
REPORT_TYPES: dict[str, ResearchIntent] = {
    "Collection": ResearchIntent.COLLECTION,
    "Designer": ResearchIntent.PERSON_PROFILE,
    "House": ResearchIntent.BRAND_OVERVIEW,
    "House in a period": ResearchIntent.BRAND_PERIOD,
    "Designer at a house": ResearchIntent.BRAND_DIRECTOR_ERA,
    "Trend": ResearchIntent.GENERAL_TOPIC,
}
SEASONS: dict[str, SeasonType] = {
    "Fall/Winter": SeasonType.FW,
    "Spring/Summer": SeasonType.SS,
    "Pre-Fall": SeasonType.PRE_FALL,
    "Resort": SeasonType.RESORT,
    "Couture Spring/Summer": SeasonType.COUTURE_SS,
    "Couture Fall/Winter": SeasonType.COUTURE_FW,
}
LINES: dict[str, Line | None] = {
    "Default for the season": None,
    "Womenswear ready-to-wear": Line.WOMENSWEAR_RTW,
    "Menswear": Line.MENSWEAR,
    "Haute couture": Line.COUTURE,
    "Pre-collections": Line.PRE_COLLECTION,
}


@dataclass
class FormOptions:
    houses: list[str]
    designers: list[str]  # every designer in the tenure data
    designers_by_house: dict[str, list[str]]
    years_by_house: dict[str, tuple[int, int]]  # what the tenure data covers


def form_options(resolver: EntityResolver, as_of: date) -> FormOptions:
    houses: list[str] = []
    by_house: dict[str, list[str]] = {}
    years: dict[str, tuple[int, int]] = {}
    for brand in resolver.brands.values():
        tenures = sorted((t for t in resolver.seed.tenures if t.brand_id == brand.brand_id), key=lambda t: t.start_date)
        if not tenures:
            continue
        houses.append(brand.name)
        names: list[str] = []
        for tenure in tenures:
            names += [resolver.directors[d].name for d in tenure.director_ids if resolver.directors[d].name not in names]
        by_house[brand.name] = names
        years[brand.name] = (tenures[0].start_date.year, as_of.year + 1)
    designers = sorted({name for names in by_house.values() for name in names})
    return FormOptions(houses=sorted(houses), designers=designers, designers_by_house=by_house, years_by_house=years)


@dataclass
class FormResult:
    query: ResearchQuery | None
    label: str  # human text of the query, shown and stored as raw_query
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def build_query(
    report_type: str,
    as_of: date,
    options: FormOptions,
    *,
    house: str | None = None,
    designer: str | None = None,
    season: str | None = None,
    year: int | None = None,
    line: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    topic: str | None = None,
    this_season: bool = False,
) -> FormResult:
    intent = REPORT_TYPES[report_type]
    errors: list[str] = []
    warnings: list[str] = []
    targets: list[ResearchTarget] = []
    house, designer, topic = _clean(house), _clean(designer), _clean(topic)

    if intent == ResearchIntent.COLLECTION:
        _need(errors, house=house, season=season, year=year)
        if not errors:
            targets.append(_season_target(house, designer, season, year, LINES.get(line or "")))
            _check_years(warnings, options, house, year)
        label = " ".join(p for p in (house, designer, season, str(year) if year else None) if p)
    elif intent == ResearchIntent.PERSON_PROFILE:
        _need(errors, designer=designer)
        if designer:
            targets.append(ResearchTarget(director=designer))
        label = f"Who is {designer}?" if designer else ""
    elif intent == ResearchIntent.BRAND_OVERVIEW:
        _need(errors, house=house)
        if house:
            targets.append(ResearchTarget(brand=house))
            _check_years(warnings, options, house, None)
        label = house or ""
    elif intent == ResearchIntent.BRAND_PERIOD:
        _need(errors, house=house, year_from=year_from, year_to=year_to)
        if year_from and year_to and year_from > year_to:
            errors.append("The period must start before it ends.")
        if not errors:
            targets.append(ResearchTarget(brand=house, year_from=year_from, year_to=year_to))
            _check_years(warnings, options, house, year_from)
        label = f"{house} {year_from}–{year_to}" if house else ""
    elif intent == ResearchIntent.BRAND_DIRECTOR_ERA:
        _need(errors, house=house, designer=designer)
        if house and designer:
            targets.append(ResearchTarget(brand=house, director=designer))
            _check_years(warnings, options, house, None)
            if designer not in options.designers_by_house.get(house, [designer]):
                warnings.append(f"The tenure data has no {designer} at {house}: the report will flag a conflict.")
        label = f"{designer} at {house}" if house and designer else ""
    else:  # trend
        _need(errors, topic=topic)
        label = f"{topic} this season" if this_season and topic else (topic or "")
    if errors:
        return FormResult(query=None, label=label, errors=errors, warnings=warnings)

    fields: dict = {"raw_query": label, "intent": intent, "targets": targets, "as_of_date": as_of}
    if intent == ResearchIntent.GENERAL_TOPIC:
        fields["topic"] = topic
        if this_season:
            season_type, season_year = relative_season(as_of.year, as_of.month, 0)
            fields["season_context"] = SeasonRef(season_type=season_type, year=season_year)
    try:
        return FormResult(query=ResearchQuery(**fields), label=label, warnings=warnings)
    except ValidationError as exc:
        return FormResult(query=None, label=label, errors=[e["msg"] for e in exc.errors()], warnings=warnings)


def _season_target(house, designer, season, year, line) -> ResearchTarget:
    return ResearchTarget(brand=house, director=designer, season_type=SEASONS[season], season_year=year, line=line)


def _need(errors: list[str], **values) -> None:
    for name, value in values.items():
        if value in (None, ""):
            errors.append(f"Choose a {name.replace('_', ' ')}.")


def _check_years(warnings: list[str], options: FormOptions, house: str | None, year: int | None) -> None:
    span = options.years_by_house.get(house or "")
    if span and year and not span[0] <= year <= span[1]:
        warnings.append(f"The tenure data for {house} starts in {span[0]}: the designer cannot be inferred for {year}.")
    if house and house not in options.years_by_house:
        warnings.append(f"{house} is not in the tenure data: designers will not be inferred.")


def _clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None
