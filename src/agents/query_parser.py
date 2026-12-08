"""Query parser (D6): LLM extraction -> deterministic normalizer -> tenure resolver.

The LLM only extracts what the user wrote. Seasons, periods, relative time and
director inference are resolved deterministically afterwards.
"""

from datetime import date
from functools import cache

from pydantic import BaseModel, Field, ValidationError

from src.config import ConfigError, llm_temperature, model_name
from src.llm.client import OpenAIStructuredLLM, StructuredLLM
from src.models.query import (
    Line,
    ResearchIntent,
    ResearchQuery,
    ResearchTarget,
    SeasonRef,
)
from src.resolvers.entity_resolver import EntityResolver, ResolutionResult
from src.utils.seasons import (
    normalize_season,
    parse_period,
    relative_season,
    relative_season_offset,
)

# ------------------------------------------------------------------ LLM schema
# No defaults: every field is required-but-nullable, which keeps the schema
# valid for strict structured outputs.


class ExtractedTarget(BaseModel):
    brand: str | None = Field(description="Fashion house as written, e.g. 'Dior'. Null if not mentioned.")
    director: str | None = Field(description="Designer as written, e.g. 'Galliano'. Null if not named by the user.")
    season_text: str | None = Field(
        description="Season words exactly as written, with the year: 'Fall/Winter 2007', 'FW07', 'Pre-Fall 2027'."
    )
    line: Line | None = Field(description="Only if the user names it: menswear, couture, or womenswear ready-to-wear.")
    collection_name: str | None = Field(description="A named collection or show, if given.")
    period_text: str | None = Field(description="A time span as written: 'the 1990s', '2013-2025', 'since 2016'.")
    year_from: int | None = Field(description="Only if the user wrote an explicit start year.")
    year_to: int | None = Field(description="Only if the user wrote an explicit end year.")


class QueryExtraction(BaseModel):
    in_scope: bool = Field(
        description="True only for fashion research: houses, designers, collections, seasons, fashion history, trends."
    )
    intent: ResearchIntent
    targets: list[ExtractedTarget]
    topic: str | None = Field(description="Subject phrase for general_topic, otherwise null.")
    comparison_axes: list[str] = Field(description="Aspects the user explicitly asks to compare; else empty.")
    relative_time_text: str | None = Field(description="Relative time as written: 'this season', 'next season'.")


INSTRUCTIONS = """\
You extract structured parameters from a fashion research question.
Output only what the user wrote. Never add facts, dates or designers.

Intents:
- collection: one season or show of a brand or designer. "Dior FW2007", "Dior + John Galliano + Fall/Winter 2007", "Fall/Winter 2025", "Dior Pre-Fall 2027".
- brand_overview: a brand in general. "Dior", "Tell me about Loewe".
- brand_period: a brand in a time span. "What was Dior like in the 1990s?".
- brand_director_era: a brand under a named designer. "Dior under Raf Simons", "Jonathan Anderson at Loewe", "Dior + John Galliano".
- person_profile: a designer as a person. "Who is John Galliano?", "Jonathan Anderson".
- comparison: two or more things compared. "Galliano Dior vs Anderson Dior". One target per side.
- general_topic: trends or themes not about one brand or designer. "Luxury fashion trends this season". No targets; put the subject in topic.

Rules:
- in_scope: true only when the question is about fashion: houses, designers, collections, seasons, fashion
  history or trends. Anything else (other subjects, or tasks such as writing code, poems or advice): false,
  with intent general_topic, no targets and the request as topic.
- Exactly one target for every intent except comparison (two or more) and general_topic (none).
- brand / director: as written (fix obvious misspellings only). Null if absent. Never fill in a designer the user did not name.
- season_text: the season words exactly as written, including the year. Do not translate, expand or disambiguate ("Fall 2027" stays "Fall 2027").
- period_text: a time span as written. Set year_from / year_to only for explicit years.
- line: only when the user says menswear, couture / haute couture, or ready-to-wear. Pre-Fall, Resort and Cruise belong in season_text.
- relative_time_text: phrases like "this season", "last season", "next season", as written.
- comparison_axes: only aspects the user explicitly asks to compare; otherwise an empty list.
"""


OUT_OF_SCOPE = (
    "query_parser: out of scope: this agent answers fashion research questions (houses, designers, "
    "collections, seasons, fashion history, trends)"
)

# ---------------------------------------------------------------------- result


class ParseResult(BaseModel):
    query: ResearchQuery | None = None
    extraction: QueryExtraction | None = None
    errors: list[str] = Field(default_factory=list)


@cache
def _default_resolver() -> EntityResolver:
    return EntityResolver()


def parse_query(
    raw_query: str,
    *,
    as_of: date | None = None,
    llm: StructuredLLM | None = None,
    resolver: EntityResolver | None = None,
    resolve: bool = True,
) -> ParseResult:
    """Parse a question into a ResearchQuery. Never raises: failures are
    returned in `errors` (the graph node copies them to state.errors).

    With `resolve=False` tenures are left for the graph's entity_resolver node
    (see `resolve_targets`).
    """
    as_of = as_of or date.today()
    if not raw_query.strip():
        return ParseResult(errors=["query_parser: empty query"])

    try:
        model = model_name("fast")
        temperature = llm_temperature()
        extraction = (llm or OpenAIStructuredLLM()).parse(
            model=model,
            instructions=INSTRUCTIONS,
            user_input=raw_query.strip(),
            schema=QueryExtraction,
            temperature=temperature,
        )
    except ConfigError as exc:
        return ParseResult(errors=[f"query_parser: configuration: {exc}"])
    except Exception as exc:  # noqa: BLE001 - nodes must not crash the graph
        return ParseResult(errors=[f"query_parser: LLM extraction failed: {exc}"])

    if not extraction.in_scope:
        # M8 scope guard: nothing is searched, so an off-topic question costs no search credits.
        return ParseResult(extraction=extraction, errors=[OUT_OF_SCOPE])

    try:
        query = normalize_extraction(extraction, raw_query, as_of, resolver or _default_resolver(), resolve=resolve)
    except ValidationError as exc:
        problems = "; ".join(error["msg"] for error in exc.errors())
        return ParseResult(extraction=extraction, errors=[f"query_parser: extraction does not fit the query schema: {problems}"])
    except Exception as exc:  # noqa: BLE001
        return ParseResult(extraction=extraction, errors=[f"query_parser: normalization failed: {exc}"])
    return ParseResult(query=query, extraction=extraction)


# ------------------------------------------------------------------ normalizer


def normalize_extraction(
    extraction: QueryExtraction, raw_query: str, as_of: date, resolver: EntityResolver, resolve: bool = True
) -> ResearchQuery:
    """Deterministic: turn raw LLM text into typed targets, then resolve tenures."""
    parse_notes: list[str] = []
    season_context = None
    offset = relative_season_offset(extraction.relative_time_text or raw_query)
    if offset is not None:
        kind, year = relative_season(as_of.year, as_of.month, offset)
        season_context = SeasonRef(season_type=kind, year=year)
        phrase = extraction.relative_time_text or "relative season"
        parse_notes.append(
            f"'{phrase}' resolved to {kind.value} {year} from as_of_date {as_of.isoformat()} "
            f"(latest runway season shown by then, offset {offset:+d})"
        )

    targets = [_normalize_target(item, as_of, resolver, season_context) for item in extraction.targets]
    query = ResearchQuery(
        raw_query=raw_query,
        intent=extraction.intent,
        targets=targets,
        topic=_clean(extraction.topic),
        comparison_axes=[axis.strip() for axis in extraction.comparison_axes if axis.strip()],
        as_of_date=as_of,
        season_context=season_context,
        parse_notes=parse_notes,
    )
    if resolve:
        resolve_targets(query, resolver)
    return query


def resolve_targets(query: ResearchQuery, resolver: EntityResolver) -> list[ResolutionResult]:
    """Run the deterministic tenure resolver on every target (in place) and
    return the full results (tenure spans etc.) for the planner."""
    return [_apply_resolution(target, resolver) for target in query.targets]


def _normalize_target(
    item: ExtractedTarget, as_of: date, resolver: EntityResolver, season_context: SeasonRef | None
) -> ResearchTarget:
    notes: list[str] = []
    fields: dict = {"line": item.line, "collection_name": _clean(item.collection_name)}

    brand = _clean(item.brand)
    if brand:
        match = resolver.find_brand(brand)
        if match is None:
            notes.append(f"brand '{brand}' not in seed data; kept as written")
        elif match.name != brand:
            notes.append(f"brand '{brand}' matched seed brand '{match.name}'")
        fields["brand"] = match.name if match else brand

    director = _clean(item.director)
    if director:
        match = resolver.find_director(director)
        if match is None:
            notes.append(f"director '{director}' not in seed data; kept as written")
        elif match.name != director:
            notes.append(f"director '{director}' matched seed director '{match.name}'")
        fields["director"] = match.name if match else director

    season_text = _clean(item.season_text)
    if season_text:
        season = normalize_season(season_text, reference_year=as_of.year)
        fields["season_year"] = season.season_year
        if len(season.candidates) == 1:
            fields["season_type"] = season.candidates[0]
        elif season.candidates:
            fields["season_candidates"] = season.candidates
            labels = " or ".join(kind.value for kind in season.candidates)
            notes.append(f"season '{season_text}' is ambiguous: {labels}")
        elif season.season_year is None:
            notes.append(f"could not read a season from '{season_text}'")
        if season.year_inferred:
            notes.append(f"year {season.season_year} inferred from two-digit '{season_text}'")
    elif season_context is not None:
        fields["season_type"] = season_context.season_type
        fields["season_year"] = season_context.year
        notes.append(f"season taken from relative time: {season_context.season_type.value} {season_context.year}")

    period_text = _clean(item.period_text)
    period = parse_period(period_text, reference_year=as_of.year) if period_text else None
    if period and (period.year_from or period.year_to):
        fields["year_from"], fields["year_to"] = period.year_from, period.year_to
        if period.year_inferred:
            notes.append(f"decade {period.year_from}s inferred from '{period_text}'")
    else:
        if period_text:
            notes.append(f"could not read a period from '{period_text}'")
        fields["year_from"], fields["year_to"] = item.year_from, item.year_to

    return ResearchTarget(**fields, resolution_notes=notes)


def _apply_resolution(target: ResearchTarget, resolver: EntityResolver) -> ResolutionResult:
    result = resolver.resolve(target)
    target.resolved_director_ids = result.resolved_director_ids
    target.resolution_outcome = result.outcome
    target.resolution_notes.extend(result.resolution_notes)
    is_season = target.season_type is not None
    if is_season and result.line is not None and target.line is None:
        target.line = result.line
    if is_season and result.season_type is not None and result.season_type != target.season_type:
        target.season_type = result.season_type
    return result


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = " ".join(value.split())
    return value or None
