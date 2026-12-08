"""M9: acceptance checks (D13) on the golden runs saved in data/runs/. No network.

The golden runs are live reports (scripts/golden_runs.py), so web content varies; these
tests check what D13 asks of them that must not vary: which designer, which tenures, which
flags, that every cited source exists, and the D11 content rules.
"""

import re

import pytest

from src.agents.claims import load_content_rules
from src.models.query import ResearchIntent, SeasonType
from src.ui.library import load_entries

ENTRIES = {entry.label: entry for entry in load_entries()}
GOLDEN = [
    "Dior Fall/Winter 2007",
    "Jonathan Anderson at Loewe",
    "Dior + John Galliano + Fall/Winter 2007",
    "Galliano Dior vs Anderson Dior",
    "Luxury fashion trends this season",
    "Dior FW2016",
    "Dior Fall 2027",
    "Who is John Galliano?",
    "What was Dior like in the 1990s?",
    "Who is Jonathan Anderson?",
]


def golden(label):
    assert label in ENTRIES, f"golden run missing from data/runs: {label} (run scripts/golden_runs.py)"
    return ENTRIES[label]


def texts(report) -> list[str]:
    def walk(section):
        yield from (c.text for c in [*section.claims, *section.analysis])
        for sub in section.subsections:
            yield from walk(sub)

    out = [t for section in report.sections for t in walk(section)]
    if report.comparison:
        out += [cell.summary.text for axis in report.comparison.axes for cell in axis.cells if cell.summary]
        out += [axis.comparison.text for axis in report.comparison.axes if axis.comparison]
    return out


@pytest.mark.parametrize("label", GOLDEN)
def test_every_golden_report_is_well_formed(label):
    report = golden(label).report
    titles = [s.title for s in report.sections]
    assert "Gaps & Conflicts" in titles and titles[-1] == "References"  # D11
    known = {s.source_id for s in [*report.sources, *report.context_sources]}
    claims = [c for section in report.sections for c in section.claims]
    claims += [c for section in report.sections for sub in section.subsections for c in sub.claims]
    for claim in claims:
        if claim.kind == "fact":
            assert claim.source_ids and set(claim.source_ids) <= known, claim.text  # every fact cited
    excluded = load_content_rules().excluded_terms
    for text in texts(report):  # D11: career facts only
        folded = text.casefold()
        assert not any(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", folded) for term in excluded), text


def designer_fact(report) -> str:
    return {f.label: f.value for f in report.header.key_facts}.get("Creative director", "")


def test_1_dior_fw2007_infers_galliano():
    entry = golden("Dior Fall/Winter 2007")
    assert entry.query.intent == ResearchIntent.COLLECTION
    assert designer_fact(entry.report) == "John Galliano"


def test_2_anderson_at_loewe_is_an_era_report():
    report = golden("Jonathan Anderson at Loewe").report
    assert report.intent == ResearchIntent.BRAND_DIRECTOR_ERA
    assert [(b.label, b.years) for b in report.header.tenures] == [("Jonathan Anderson", "2013–2025")]


def test_3_named_designer_is_consistent_with_the_seed():
    report = golden("Dior + John Galliano + Fall/Winter 2007").report
    assert designer_fact(report) == "John Galliano"
    assert not any(gap.startswith(("Dior", "Conflict")) and "conflict" in gap.casefold() and "seed" in gap.casefold()
                   for gap in report.gaps_and_conflicts)


def test_4_comparison_notes_uneven_evidence():
    report = golden("Galliano Dior vs Anderson Dior").report
    assert report.intent == ResearchIntent.COMPARISON and report.comparison is not None
    assert [s.headline for s in report.header.sides] == ["Galliano", "Anderson"]
    assert report.header.uneven  # ~15 years against under 2 (D11)


def test_5_this_season_is_resolved_from_the_date():
    entry = golden("Luxury fashion trends this season")
    context = entry.query.season_context
    assert entry.query.intent == ResearchIntent.GENERAL_TOPIC
    assert context is not None and (context.season_type, context.year) == (SeasonType.SS, 2027)


def test_e1_dior_fw2016_is_the_interim_duo_not_chiuri():
    report = golden("Dior FW2016").report
    assert designer_fact(report) == "Lucie Meier & Serge Ruffieux"


def test_e5_dior_fall_2027_flags_the_ambiguity():
    entry = golden("Dior Fall 2027")
    target = entry.query.targets[0]
    assert set(target.season_candidates) == {SeasonType.PRE_FALL, SeasonType.FW}
    assert any("ambiguous" in gap.casefold() for gap in entry.report.gaps_and_conflicts)
    assert any("not shown yet" in notice for notice in entry.report.notices)  # FW 2027 is still announced (D1)


def test_g1_galliano_profile_has_the_dior_tenure():
    report = golden("Who is John Galliano?").report
    assert report.intent == ResearchIntent.PERSON_PROFILE
    assert "1996–2011 Dior · creative director" in [f"{e.when} {e.text}" for e in report.header.timeline]
    assert "Dior" in report.header.context_values


def test_g2_dior_1990s_is_split_into_ferre_and_galliano():
    report = golden("What was Dior like in the 1990s?").report
    assert [(b.label, b.years) for b in report.header.tenures] == [
        ("Gianfranco Ferré", "1990–1996"), ("John Galliano", "1996–1999")]


def test_g3_anderson_profile_has_loewe_and_dior():
    report = golden("Who is Jonathan Anderson?").report
    timeline = [f"{e.when} {e.text}" for e in report.header.timeline]
    assert "2013–2025 Loewe · creative director" in timeline
    assert any(entry.startswith("2025–present Dior") for entry in timeline)


@pytest.mark.parametrize("label", GOLDEN)
def test_rendered_report_shows_no_image_page_titles(label):
    """D11: image source pages may have gossip in their titles (found in a live run); the report
    shows what an image is of and who published it, never the page title."""
    from src.reports.pdf import render_html

    report = golden(label).report
    html = render_html(report).split("</style>", 1)[1]
    for image in report.images:
        if image.verification_status == "verified" and image.source_title and image.source_title != image.subject:
            assert image.source_title[:40] not in html, image.source_title
