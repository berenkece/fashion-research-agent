from datetime import date

import pytest
from pydantic import ValidationError

from src.models.collection import (
    Brand,
    BrandLine,
    BrandTenure,
    Claim,
    Collection,
    CreativeDirector,
    ImageReference,
    SeasonRef,
    Source,
)
from src.models.query import (
    DEFAULT_COMPARISON_AXES,
    Line,
    ResearchIntent,
    ResearchQuery,
    ResearchTarget,
    SeasonType,
)
from src.models.report import ResearchReport
from src.reports.registry import get_report_spec
from src.utils.seasons import normalize_season

AS_OF = date(2026, 11, 28)

# Fictional house: model tests must not invent facts about real brands.
TENURE_KWARGS = {
    "brand_id": "maison-test",
    "director_ids": ["designer-a"],
    "role": "creative_director",
    "lines": [Line.WOMENSWEAR_RTW],
    "start_date": date(2001, 1, 1),
    "source_url": "https://example.com/fixture",
    "last_verified": AS_OF,
}


# Brief §2.1 and D0 query shapes, expressed as parsed targets.
@pytest.mark.parametrize(
    ("query", "intent", "targets", "topic"),
    [
        ("Dior", ResearchIntent.BRAND_OVERVIEW, [{"brand": "Dior"}], None),
        ("Jonathan Anderson", ResearchIntent.PERSON_PROFILE, [{"director": "Jonathan Anderson"}], None),
        ("Fall/Winter 2025", ResearchIntent.COLLECTION, [{"season_type": "FW", "season_year": 2025}], None),
        ("Dior + Fall/Winter 2025", ResearchIntent.COLLECTION, [{"brand": "Dior", "season_type": "FW", "season_year": 2025}], None),
        ("Jonathan Anderson + Loewe", ResearchIntent.BRAND_DIRECTOR_ERA, [{"brand": "Loewe", "director": "Jonathan Anderson"}], None),
        ("Dior + John Galliano", ResearchIntent.BRAND_DIRECTOR_ERA, [{"brand": "Dior", "director": "John Galliano"}], None),
        ("Dior + John Galliano + Fall/Winter 2007", ResearchIntent.COLLECTION, [{"brand": "Dior", "director": "John Galliano", "season_type": "FW", "season_year": 2007}], None),
        ("Loewe + Jonathan Anderson + Spring/Summer 2024", ResearchIntent.COLLECTION, [{"brand": "Loewe", "director": "Jonathan Anderson", "season_type": "SS", "season_year": 2024}], None),
        ("Dior couture FW2012", ResearchIntent.COLLECTION, [{"brand": "Dior", "line": "couture", "season_type": "COUTURE_FW", "season_year": 2012}], None),
        ("Who is John Galliano?", ResearchIntent.PERSON_PROFILE, [{"director": "John Galliano"}], None),
        ("What was Dior like in the 1990s?", ResearchIntent.BRAND_PERIOD, [{"brand": "Dior", "year_from": 1990, "year_to": 1999}], None),
        ("Galliano Dior vs Anderson Dior", ResearchIntent.COMPARISON, [{"brand": "Dior", "director": "John Galliano"}, {"brand": "Dior", "director": "Jonathan Anderson"}], None),
        ("Luxury fashion trends this season", ResearchIntent.GENERAL_TOPIC, [], "Luxury fashion trends this season"),
        ("Evolution of contemporary couture", ResearchIntent.GENERAL_TOPIC, [], "Evolution of contemporary couture"),
    ],
)
def test_query_schema_covers_supported_query_shapes(query, intent, targets, topic):
    parsed = ResearchQuery(
        raw_query=query,
        intent=intent,
        targets=[ResearchTarget(**target) for target in targets],
        topic=topic,
        as_of_date=AS_OF,
    )
    assert parsed.intent == intent
    assert len(parsed.targets) == len(targets)
    for model, expected in zip(parsed.targets, targets, strict=True):
        for field, value in expected.items():
            assert getattr(model, field) == value


@pytest.mark.parametrize(
    ("intent", "targets", "topic"),
    [
        (ResearchIntent.COMPARISON, [ResearchTarget(brand="Dior")], None),
        (ResearchIntent.COLLECTION, [], None),
        (ResearchIntent.COLLECTION, [ResearchTarget(brand="Dior"), ResearchTarget(brand="Loewe")], None),
        (ResearchIntent.GENERAL_TOPIC, [ResearchTarget(brand="Dior")], "Trends"),
        (ResearchIntent.GENERAL_TOPIC, [], None),
    ],
)
def test_target_count_must_match_intent(intent, targets, topic):
    with pytest.raises(ValidationError):
        ResearchQuery(raw_query="q", intent=intent, targets=targets, topic=topic, as_of_date=AS_OF)


def test_comparison_defaults_to_brief_axes_and_keeps_explicit_axes():
    targets = [ResearchTarget(director="Designer A"), ResearchTarget(director="Designer B")]
    default = ResearchQuery(raw_query="A vs B", intent="comparison", targets=targets, as_of_date=AS_OF)
    explicit = ResearchQuery(
        raw_query="A vs B on colour", intent="comparison", targets=targets,
        comparison_axes=["Color palette"], as_of_date=AS_OF,
    )
    assert default.comparison_axes == list(DEFAULT_COMPARISON_AXES)
    assert explicit.comparison_axes == ["Color palette"]


def test_entity_and_collection_models_support_duos_and_collection_metadata():
    seed_meta = {"source_url": "https://example.com/fixture", "last_verified": AS_OF}
    brand = Brand(brand_id="maison-test", name="Maison Test", **seed_meta)
    directors = [
        CreativeDirector(director_id="designer-a", name="Designer A", **seed_meta),
        CreativeDirector(director_id="designer-b", name="Designer B", **seed_meta),
    ]
    tenure = BrandTenure(
        **{
            **TENURE_KWARGS,
            "director_ids": [d.director_id for d in directors],
            "role": "interim",
            "lines": [Line.WOMENSWEAR_RTW, Line.COUTURE],
        },
        end_date=date(2002, 1, 1),
        first_collection={"season_type": "FW", "year": 2001},
        last_collection={"season_type": "SS", "year": 2002},
    )
    collection = Collection(
        collection_id="maison-test-fw2001",
        brand_id=brand.brand_id,
        director_ids=[d.director_id for d in directors],
        collection_name="Maison Test Fall/Winter 2001",
        line=Line.WOMENSWEAR_RTW,
        season_type=SeasonType.FW,
        season_year=2001,
        status="announced",
    )
    assert tenure.director_ids == ["designer-a", "designer-b"]
    assert tenure.first_collection == SeasonRef(season_type=SeasonType.FW, year=2001)
    assert collection.director_ids == ["designer-a", "designer-b"]
    assert collection.status == "announced"


@pytest.mark.parametrize(
    "overrides",
    [
        {"director_ids": []},
        {"lines": []},
        {"end_date": date(2000, 1, 1)},
        {"first_collection": {"season_type": "FW", "year": 2005}, "last_collection": {"season_type": "SS", "year": 2003}},
        {"last_verified": None},
    ],
)
def test_tenure_rejects_inconsistent_rows(overrides):
    with pytest.raises(ValidationError):
        BrandTenure(**{**TENURE_KWARGS, **overrides})


def test_brand_line_supports_open_and_closed_lines():
    common = {"brand_id": "maison-test", "note": "fixture", "source_url": "https://example.com/fixture", "last_verified": AS_OF}
    open_line = BrandLine(line=Line.MENSWEAR, active_from=date(2000, 1, 1), **common)
    closed = BrandLine(line=Line.COUTURE, active_from=date(2000, 1, 1), active_to=date(2010, 1, 1), **common)
    start_unknown = BrandLine(line=Line.PRE_COLLECTION, **common)
    assert open_line.active_to is None
    assert closed.active_to == date(2010, 1, 1)
    assert start_unknown.active_from is None
    with pytest.raises(ValidationError):
        BrandLine(line=Line.COUTURE, active_from=date(2010, 1, 1), active_to=date(2000, 1, 1), **common)


def test_claim_source_and_report_models_keep_facts_separate_from_interpretation():
    claim = Claim(text="Maison Test appointed Designer A.", kind="fact", source_ids=["S1"], status="single_source")
    analysis = Claim(text="This marks a shift in house direction.", kind="interpretation", status="unverified")
    source = Source(
        source_id="S1", title="Appointment", publisher="Maison Test",
        url="https://example.com/appointment", source_type="official",
        tier=1, retrieved_at="2026-11-28T12:00:00Z",
    )
    report = ResearchReport(title="Test", intent="brand_director_era", sources=[source], gaps_and_conflicts=[])
    assert claim.kind == "fact"
    assert analysis.kind == "interpretation"
    assert report.sources[0].source_id == "S1"


def test_fact_claim_without_sources_is_rejected():
    with pytest.raises(ValidationError):
        Claim(text="Unsourced fact.", kind="fact", status="unverified")


def test_year_range_is_validated():
    with pytest.raises(ValidationError):
        ResearchTarget(year_from=2025, year_to=1990)


@pytest.mark.parametrize(
    ("model", "kwargs"),
    [
        (BrandTenure, {**TENURE_KWARGS, "role": "invalid"}),
        (Collection, {"collection_id": "invalid", "brand_id": "x", "director_ids": [], "collection_name": "Invalid", "line": "invalid", "season_type": "FW", "season_year": 2007, "status": "shown"}),
        (Collection, {"collection_id": "invalid", "brand_id": "x", "director_ids": [], "collection_name": "Invalid", "line": "menswear", "season_type": "FW", "season_year": 2007, "status": "invalid"}),
        (SeasonRef, {"season_type": "WINTER", "year": 2007}),
        (Claim, {"text": "Invalid", "kind": "rumor", "status": "verified"}),
        (Claim, {"text": "Invalid", "kind": "fact", "source_ids": ["S1"], "status": "unknown"}),
        (Source, {"source_id": "S1", "title": "t", "publisher": "p", "url": "u", "source_type": "s", "tier": 4, "retrieved_at": "2026-11-28T12:00:00Z"}),
        (ImageReference, {"image_id": "I1", "image_url": "https://example.com/look.jpg", "source_url": "https://example.com", "caption": "Look", "verification_status": "unknown", "verification_reason": "Invalid status"}),
        (ResearchReport, {"title": "Invalid", "intent": "unknown"}),
    ],
)
def test_invalid_literal_values_raise_validation_error(model, kwargs):
    with pytest.raises(ValidationError):
        model(**kwargs)


@pytest.mark.parametrize(
    ("text", "candidates", "year", "ambiguous"),
    [
        ("Fall/Winter 2025", [SeasonType.FW], 2025, False),
        ("Dior FW2007", [SeasonType.FW], 2007, False),
        ("AW2025", [SeasonType.FW], 2025, False),
        ("F/W 2025", [SeasonType.FW], 2025, False),
        ("Fall-Winter 2025", [SeasonType.FW], 2025, False),
        ("Autumn/Winter 2025", [SeasonType.FW], 2025, False),
        ("Autumn 2025", [SeasonType.FW], 2025, False),
        ("Spring/Summer 2024", [SeasonType.SS], 2024, False),
        ("S/S 2024", [SeasonType.SS], 2024, False),
        ("Spring 2025", [SeasonType.SS], 2025, False),
        ("Cruise 2026", [SeasonType.RESORT], 2026, False),
        ("Resort 2026", [SeasonType.RESORT], 2026, False),
        ("Pre-Fall 2027", [SeasonType.PRE_FALL], 2027, False),
        ("Prefall 2027", [SeasonType.PRE_FALL], 2027, False),
        ("Fall 2027", [SeasonType.PRE_FALL, SeasonType.FW], 2027, True),
        ("Haute Couture Spring/Summer 2024", [SeasonType.COUTURE_SS], 2024, False),
        ("Couture FW2012", [SeasonType.COUTURE_FW], 2012, False),
        ("Fall 2012 Couture", [SeasonType.COUTURE_FW], 2012, False),
        ("Couture 2012", [SeasonType.COUTURE_SS, SeasonType.COUTURE_FW], 2012, True),
        ("Dior", [], None, False),
    ],
)
def test_season_normalization(text, candidates, year, ambiguous):
    resolved = normalize_season(text)
    assert resolved.candidates == candidates
    assert resolved.season_year == year
    assert resolved.ambiguous is ambiguous
    assert resolved.year_inferred is False


@pytest.mark.parametrize(
    ("text", "candidates", "year"),
    [
        ("FW07", [SeasonType.FW], 2007),
        ("FW '07", [SeasonType.FW], 2007),
        ("SS26", [SeasonType.SS], 2026),
        ("FW97", [SeasonType.FW], 1997),
        ("SS28", [SeasonType.SS], 2028),  # upcoming season within the window
        ("SS29", [SeasonType.SS], 1929),  # no brand-specific cut-off: 1920s houses are in scope
    ],
)
def test_two_digit_years_resolve_against_reference_year(text, candidates, year):
    resolved = normalize_season(text, reference_year=AS_OF.year)
    assert resolved.candidates == candidates
    assert resolved.season_year == year
    assert resolved.year_inferred is True


def test_two_digit_year_without_reference_is_not_guessed():
    resolved = normalize_season("FW07")
    assert resolved.candidates == [SeasonType.FW]
    assert resolved.season_year is None
    assert resolved.year_inferred is False


def test_four_digit_year_ignores_reference_year():
    resolved = normalize_season("Spring/Summer 1925", reference_year=AS_OF.year)
    assert resolved.season_year == 1925
    assert resolved.year_inferred is False


@pytest.mark.parametrize("intent", list(ResearchIntent))
def test_all_report_intents_have_pluggable_specs(intent):
    spec = get_report_spec(intent)
    assert spec.intent == intent
    assert spec.research_tasks
    # D11: Gaps & Conflicts and References are always present.
    assert "Gaps & Conflicts" in spec.sections
    assert spec.sections[-1] == "References"


def test_comparison_is_only_enabled_for_comparison_intent():
    for intent in ResearchIntent:
        assert get_report_spec(intent).includes_comparison is (intent == ResearchIntent.COMPARISON)


def test_report_model_supports_images_and_gaps():
    report = ResearchReport(
        title="Maison Test FW2001",
        intent="collection",
        images=[ImageReference(
            image_id="I1", image_url="https://example.com/look.jpg",
            source_url="https://example.com/source", caption="Look",
            verification_status="unverified", verification_reason="Fixture-only URL",
        )],
        gaps_and_conflicts=["No verified show imagery is available."],
    )
    assert len(report.images) == 1
    assert report.gaps_and_conflicts
