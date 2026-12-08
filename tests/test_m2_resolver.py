from pathlib import Path

import pytest

from src.models.query import Line, ResearchTarget, SeasonType
from src.resolvers import entity_resolver
from src.resolvers.entity_resolver import (
    EntityResolver,
    SeedData,
    load_seed,
    load_seed_file,
)
from src.utils.seasons import LINE_SEASON_TYPES, season_key

FIXTURE = Path(__file__).parent / "fixtures" / "maison_test.json"


@pytest.fixture(scope="module")
def resolver():
    return EntityResolver()


@pytest.fixture(scope="module")
def maison():
    return EntityResolver(load_seed_file(FIXTURE))


def season(brand, season_type, year, **extra):
    return ResearchTarget(brand=brand, season_type=season_type, season_year=year, **extra)


def joined(result):
    return " | ".join(result.resolution_notes)


# ------------------------------------------------------------- seed integrity


def test_seed_rows_validate_and_carry_sources():
    seed = load_seed()
    rows = [*seed.brands, *seed.directors, *seed.tenures, *seed.brand_lines]
    assert rows
    for row in rows:
        assert row.source_url.startswith("https://")
        assert row.last_verified is not None


@pytest.mark.parametrize("seed", [load_seed(), load_seed_file(FIXTURE)], ids=["seed", "fixture"])
def test_each_season_resolves_to_at_most_one_tenure(seed: SeedData):
    # D4 invariant: brand + line + season -> at most one tenure, no shared boundaries.
    resolver = EntityResolver(seed)
    for brand in seed.brands:
        for line, season_types in LINE_SEASON_TYPES.items():
            for year in range(1945, 2031):
                for season_type in season_types:
                    matches = resolver._tenures_at(brand.brand_id, line, season_key(season_type, year))
                    assert len(matches) <= 1, (brand.brand_id, line, season_type, year)


def test_resolver_code_has_no_house_specific_logic():
    source = Path(entity_resolver.__file__).read_text(encoding="utf-8").casefold()
    for name in ("dior", "loewe", "galliano", "anderson", "chiuri"):
        assert name not in source


# ------------------------------------------------------------ acceptance E1-E4


def test_e1_dior_fw2016_resolves_interim_duo_not_chiuri(resolver):
    result = resolver.resolve(season("Dior", SeasonType.FW, 2016))
    assert result.outcome == "resolved"
    assert result.resolved_director_ids == ["lucie-meier", "serge-ruffieux"]


def test_e2_dior_fw2011_states_the_dismissal_without_cause(resolver):
    # D11 (v5): the accurate verb and the date, no reasons; a dismissal is never softened to "left".
    result = resolver.resolve(season("Dior", SeasonType.FW, 2011))
    notes = joined(result)
    assert result.outcome == "resolved"
    assert result.resolved_director_ids == ["john-galliano"]
    assert "last womenswear_rtw collection under John Galliano; tenure ended 2011-03-01" in notes
    assert "Dior dismissed John Galliano on 1 March 2011" in notes
    assert "shown on 4 March 2011 without him" in notes
    assert "left Dior" not in notes


def test_seed_exit_notes_give_no_causes(resolver):
    # D11: no reasons, allegations, legal proceedings or quotes in career-exit notes.
    cause_words = ("because", "after ", "due to", "remarks", "arrest", "court", "trial", "convicted", "alleg", "video")
    for tenure in resolver.seed.tenures:
        text = (tenure.last_collection_note or "").split("(source:")[0].casefold()
        assert not any(word in text for word in cause_words), text


def test_e3_dior_fw2025_resolves_chiuri_not_anderson(resolver):
    result = resolver.resolve(season("Dior", SeasonType.FW, 2025))
    assert result.resolved_director_ids == ["maria-grazia-chiuri"]


def test_e4_dior_galliano_fw2020_is_conflict(resolver):
    result = resolver.resolve(season("Dior", SeasonType.FW, 2020, director="John Galliano"))
    assert result.outcome == "conflict"
    assert result.resolved_director_ids == ["maria-grazia-chiuri"]
    assert any(note.startswith("conflict:") for note in result.resolution_notes)


def test_named_director_consistent_with_seed_is_resolved(resolver):
    result = resolver.resolve(season("Dior", SeasonType.FW, 2007, director="Galliano"))
    assert result.outcome == "resolved"
    assert result.resolved_director_ids == ["john-galliano"]


# ------------------------------------------------------- lines and boundaries


def test_no_line_defaults_to_rtw_and_names_other_lines(resolver):
    # D4 example: FW2012 RTW by Bill Gaytten, couture by Raf Simons.
    result = resolver.resolve(season("Dior", SeasonType.FW, 2012))
    assert result.line == Line.WOMENSWEAR_RTW
    assert result.resolved_director_ids == ["bill-gaytten"]
    notes = joined(result)
    assert "couture (COUTURE_FW 2012): Raf Simons" in notes
    assert "menswear (FW 2012): Kris Van Assche" in notes


def test_couture_season_infers_couture_line(resolver):
    result = resolver.resolve(season("Dior", SeasonType.COUTURE_FW, 2012))
    assert result.line == Line.COUTURE
    assert result.resolved_director_ids == ["raf-simons"]
    assert "first couture collection under Raf Simons" in joined(result)


def test_dublin_pre_fall_2027_resolves_anderson(resolver):
    result = resolver.resolve(season("Dior", SeasonType.PRE_FALL, 2027))
    assert result.outcome == "resolved"
    assert result.line == Line.PRE_COLLECTION
    assert result.resolved_director_ids == ["jonathan-anderson"]


def test_uncovered_pre_collection_is_unknown_not_inactive(resolver):
    # Resort 2017 was before Chiuri's first collection; seed doesn't cover it.
    result = resolver.resolve(season("Dior", SeasonType.RESORT, 2017))
    assert result.outcome == "unknown_in_seed"


def test_menswear_before_seed_coverage_is_unknown_but_before_line_is_inactive(resolver):
    covered_gap = resolver.resolve(season("Dior", SeasonType.FW, 1995, line=Line.MENSWEAR))
    before_line = resolver.resolve(season("Dior", SeasonType.FW, 1965, line=Line.MENSWEAR))
    assert covered_gap.outcome == "unknown_in_seed"
    assert before_line.outcome == "line_not_active"


def test_pre_rtw_era_falls_back_to_couture(resolver):
    result = resolver.resolve(season("Dior", SeasonType.FW, 1955))
    assert result.outcome == "resolved"
    assert result.line == Line.COUTURE
    assert result.season_type == SeasonType.COUTURE_FW
    assert result.resolved_director_ids == ["christian-dior"]
    assert "womenswear_rtw was not active" in joined(result)


def test_explicit_rtw_before_rtw_existed_is_line_not_active(resolver):
    result = resolver.resolve(season("Dior", SeasonType.FW, 1955, line=Line.WOMENSWEAR_RTW))
    assert result.outcome == "line_not_active"


def test_loewe_has_no_couture_line(resolver):
    result = resolver.resolve(season("Loewe", SeasonType.COUTURE_SS, 2020))
    assert result.outcome == "line_not_active"


def test_season_type_from_wrong_line_is_conflict(resolver):
    result = resolver.resolve(season("Dior", SeasonType.COUTURE_FW, 2020, line=Line.MENSWEAR))
    assert result.outcome == "conflict"


def test_season_without_year_is_ambiguous(resolver):
    result = resolver.resolve(ResearchTarget(brand="Dior", season_type=SeasonType.FW))
    assert result.outcome == "ambiguous"


# ------------------------------------------------------------ periods and eras


def test_g2_dior_1990s_splits_by_tenure(resolver):
    result = resolver.resolve(ResearchTarget(brand="Dior", year_from=1990, year_to=1999))
    assert result.outcome == "resolved"
    assert result.resolved_director_ids == ["gianfranco-ferre", "john-galliano"]
    notes = joined(result)
    assert "Gianfranco Ferré: 1990–1996 (womenswear_rtw, couture)" in notes
    assert "John Galliano: 1996–1999 (womenswear_rtw, couture)" in notes
    assert "menswear: no tenure in seed for 1990–1999" in notes
    assert set(result.resolved_by_line) == {Line.WOMENSWEAR_RTW, Line.COUTURE}


def test_year_without_season_is_one_year_period(resolver):
    result = resolver.resolve(ResearchTarget(brand="Dior", season_year=2016, line=Line.WOMENSWEAR_RTW))
    # Raf Simons left in Oct 2015, so 2016 is the interim duo, then Chiuri.
    assert result.resolved_director_ids == ["lucie-meier", "serge-ruffieux", "maria-grazia-chiuri"]


def test_loewe_anderson_era(resolver):
    result = resolver.resolve(ResearchTarget(brand="Loewe", director="Jonathan Anderson"))
    assert result.outcome == "resolved"
    assert result.resolved_director_ids == ["jonathan-anderson"]
    assert [(span.year_from, span.year_to) for span in result.tenures] == [(2013, 2025)]


def test_director_with_no_tenure_at_brand_is_conflict(resolver):
    result = resolver.resolve(ResearchTarget(brand="Loewe", director="John Galliano"))
    assert result.outcome == "conflict"


def test_g3_anderson_career_spans_brands(resolver):
    result = resolver.resolve(ResearchTarget(director="Jonathan Anderson"))
    assert result.outcome == "resolved"
    spans = [(span.brand_id, span.year_from, span.year_to) for span in result.tenures]
    assert spans == [("loewe", 2013, 2025), ("dior", 2025, None)]
    dior = result.tenures[1]
    assert set(dior.lines) == {Line.MENSWEAR, Line.WOMENSWEAR_RTW, Line.COUTURE, Line.PRE_COLLECTION}


# --------------------------------------------------------------- unknowns


def test_unknown_brand_has_no_silent_resolution(resolver):
    result = resolver.resolve(ResearchTarget(brand="Unknown Brand", season_year=2025))
    assert result.outcome == "unknown_in_seed"
    assert result.resolved_director_ids == []
    assert result.resolution_notes == ["brand not in seed data"]


def test_unknown_director_is_not_guessed(resolver):
    result = resolver.resolve(ResearchTarget(brand="Dior", director="Unknown Designer"))
    assert result.outcome == "unknown_in_seed"


def test_brand_and_director_names_match_aliases_and_accents(resolver):
    result = resolver.resolve(ResearchTarget(brand="Christian Dior", director="Gianfranco Ferre"))
    assert result.resolved_director_ids == ["gianfranco-ferre"]


# ------------------------------------------- generality (fictional house, D6)


@pytest.mark.parametrize(
    ("line", "season_type", "year", "outcome", "ids"),
    [
        (Line.WOMENSWEAR_RTW, SeasonType.FW, 2010, "resolved", ["founder"]),
        (Line.MENSWEAR, SeasonType.FW, 2010, "resolved", ["founder"]),
        (Line.COUTURE, SeasonType.COUTURE_FW, 2010, "resolved", ["founder"]),
        (Line.MENSWEAR, SeasonType.FW, 2005, "line_not_active", []),  # menswear opens 2010
        (Line.COUTURE, SeasonType.COUTURE_FW, 2018, "line_not_active", []),  # couture closed
        (Line.WOMENSWEAR_RTW, SeasonType.FW, 2018, "unknown_in_seed", []),  # active, nobody in seed
        (Line.COUTURE, SeasonType.COUTURE_FW, 2022, "resolved", ["successor"]),  # reopened
        (Line.MENSWEAR, SeasonType.FW, 2022, "resolved", ["successor"]),
        (Line.WOMENSWEAR_RTW, SeasonType.FW, 2022, "unknown_in_seed", []),
        (Line.COUTURE, SeasonType.COUTURE_FW, 2026, "resolved", ["founder"]),  # founder returns
    ],
)
def test_fictional_house_lifecycle(maison, line, season_type, year, outcome, ids):
    result = maison.resolve(season("Maison Test", season_type, year, line=line))
    assert result.outcome == outcome
    assert result.resolved_director_ids == ids


def test_fictional_house_no_line_reports_other_lines(maison):
    result = maison.resolve(season("MT", SeasonType.FW, 2022))
    assert result.outcome == "unknown_in_seed"


def test_fictional_house_returning_director_has_two_spans(maison):
    result = maison.resolve(ResearchTarget(brand="Maison Test", director="Founder Designer"))
    spans = [(span.year_from, span.year_to, set(span.lines)) for span in result.tenures]
    # Menswear only opened in 2010, so the first tenure's menswear span starts there.
    assert spans == [
        (2000, 2015, {Line.WOMENSWEAR_RTW, Line.COUTURE}),
        (2010, 2015, {Line.MENSWEAR}),
        (2024, None, {Line.WOMENSWEAR_RTW, Line.MENSWEAR, Line.COUTURE}),
    ]


def test_fictional_house_period_spans_closed_and_reopened_couture(maison):
    result = maison.resolve(ResearchTarget(brand="Maison Test", line=Line.COUTURE, year_from=2000, year_to=2026))
    assert result.resolved_director_ids == ["founder", "successor"]
    years = [(span.director_ids, span.year_from, span.year_to) for span in result.tenures]
    assert years == [(["founder"], 2000, 2015), (["successor"], 2021, 2024), (["founder"], 2024, 2026)]


@pytest.mark.parametrize(
    ("written", "director_id"),
    [
        ("J Anderson", "jonathan-anderson"),  # found in the app: "j andersons dior vs j andersons loewe"
        ("J. Anderson", "jonathan-anderson"),
        ("M G Chiuri", "maria-grazia-chiuri"),
        ("MG Chiuri", "maria-grazia-chiuri"),
        ("K Van Assche", "kris-van-assche"),
        ("J Andersons", "jonathan-anderson"),  # possessive, as typed in the app
        ("J Anderson's", "jonathan-anderson"),
        ("Galliano’s", "john-galliano"),
        ("Simons", "raf-simons"),  # a name ending in s is matched as written first
        ("Jones", "kim-jones"),
        ("X Anderson", None),  # initial does not fit
        ("Jonathan", None),  # a first name alone is not enough
    ],
)
def test_initials_and_surname_match_one_designer(resolver, written, director_id):
    found = resolver.find_director(written)
    assert (found.director_id if found else None) == director_id


def test_initials_never_guess_between_two_designers():
    fixture = EntityResolver(load_seed_file(FIXTURE))  # "Founder Designer" and "Successor Designer"
    assert fixture.find_director("F Designer").director_id == "founder"
    assert fixture.find_director("Designer") is None
