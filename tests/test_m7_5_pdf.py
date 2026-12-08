"""M7.5: report header data, content-driven HTML (theme B) and PDF export.

No network: reports are built from fixtures (fictional Maison Test house, `.invalid`
domains); image downloads go through an httpx2 MockTransport or a fake fetcher.
"""

import io
from datetime import UTC, date, datetime
from pathlib import Path

import httpx2
import pytest

from src import cli
from src.agents.report_generator import build_report
from src.models.analysis import AnalysisResult, CareerEvent, SectionedClaim
from src.models.collection import Claim, ImageReference, Source
from src.models.comparison import Comparison, ComparisonAxis, ComparisonCell
from src.models.query import (
    ResearchIntent,
    ResearchQuery,
    ResearchTarget,
    SeasonRef,
    SeasonType,
)
from src.models.report import ReportHeader, SideHeader
from src.reports import pdf as pdf_module
from src.reports.header import build_header
from src.reports.pdf import (
    default_pdf_path,
    fetch_images,
    hero_size,
    page_sections,
    render_html,
    resolve_css_variables,
    running_title,
    sub_size,
)
from src.resolvers.entity_resolver import EntityResolver, load_seed_file

AS_OF = date(2026, 12, 3)
FIXTURE = Path(__file__).parent / "fixtures" / "maison_test.json"
AT = datetime(2026, 12, 3, tzinfo=UTC)


@pytest.fixture(scope="module")
def resolver():
    return EntityResolver(load_seed_file(FIXTURE))


def weasyprint_or_skip():
    try:
        return pdf_module.load_weasyprint()
    except OSError as exc:  # Pango/GLib not installed on this machine
        pytest.skip(f"WeasyPrint native libraries unavailable: {exc}")


def query(intent, *targets, **fields) -> ResearchQuery:
    return ResearchQuery(raw_query="q", intent=intent, targets=list(targets), as_of_date=AS_OF, **fields)


def source(sid, publisher="Press One", tier=1, kind="press") -> Source:
    return Source(source_id=sid, title=f"Page {sid}", publisher=publisher, url=f"https://{sid.lower()}.invalid/p",
                  source_type=kind, tier=tier, retrieved_at=AT)


def web(cid, text, section, ids, status="verified", group=None, **details) -> SectionedClaim:
    return SectionedClaim(claim_id=cid, section=section, group=group,
                          claim=Claim(text=text, kind="fact", source_ids=ids, status=status), **details)


def seed(cid, text, section, group=None) -> SectionedClaim:
    return SectionedClaim(claim_id=cid, section=section, group=group,
                          claim=Claim(text=text, kind="fact", source_ids=["S9"], status="verified", origin="seed"))


def image(url, status="verified", **fields) -> ImageReference:
    return ImageReference(image_id="I1", image_url=url, source_url="https://press-one.invalid/i", caption="c",
                          verification_status=status, verification_reason="r", subject="Maison Test",
                          source_title="Maison Test Fall 2010", source_publisher="Press One", source_tier=1, **fields)


def report_for(resolver, research_query, analysis=None, **kwargs):
    from src.agents.query_parser import resolve_targets

    resolutions = resolve_targets(research_query, resolver)
    return build_report(research_query, analysis or AnalysisResult(), [], None, [], [], resolutions=resolutions,
                        brand_names={i: b.name for i, b in resolver.brands.items()}, **kwargs)


FW2010 = ResearchTarget(brand="Maison Test", season_type=SeasonType.FW, season_year=2010)


# ------------------------------------------------------------------ header


def test_collection_header_with_sourced_venue_and_date(resolver):
    analysis = AnalysisResult(claims=[
        web("C1", "Shown in Paris.", "Collection Overview", ["S1", "S2"], venue="Palais de Fixture, Paris",
            show_date=date(2010, 3, 3)),
        web("C2", "Shown on 4 March.", "Collection Overview", ["S3"], status="conflicting",
            show_date=date(2010, 3, 4)),
    ])
    header = report_for(resolver, query(ResearchIntent.COLLECTION, FW2010), analysis).header
    assert (header.headline, header.subtitle, header.status) == ("Maison Test", "Fall/Winter 2010", None)
    facts = {fact.label: fact for fact in header.key_facts}
    assert facts["House"].value == "Maison Test" and facts["Line"].value == "Womenswear ready-to-wear"
    assert facts["Creative director"].value == "Founder Designer"
    venue = facts["Venue · Date"]
    assert venue.value == "Palais de Fixture, Paris · 3 Mar 2010" and venue.source_ids == ["S1", "S2"]


def test_collection_header_without_venue_has_no_empty_fact(resolver):
    header = report_for(resolver, query(ResearchIntent.COLLECTION, FW2010)).header
    assert [fact.label for fact in header.key_facts] == ["House", "Line", "Creative director"]


def test_announced_collection_status(resolver):
    target = ResearchTarget(brand="Maison Test", season_type=SeasonType.SS, season_year=2028)
    header = report_for(resolver, query(ResearchIntent.COLLECTION, target)).header
    assert header.status == "announced" and "no looks" in header.status_note


def test_person_timeline_merges_tenure_data_and_sourced_events(resolver):
    def event(cid, kind, house, year):
        return web(cid, f"{kind} {house}", "Career in brief", [f"S{cid[1:]}"],
                   career_event=CareerEvent(person="Founder Designer", house=house, event=kind, when=date(year, 1, 1)))

    analysis = AnalysisResult(claims=[
        event("C1", "appointed", "Other House", 1994),
        event("C2", "dismissed", "Other House", 1999),
        event("C3", "appointed", "Maison Test", 2000),  # same as the seed's start: not repeated
        web("C4", "Someone else left", "Career in brief", ["S4"],
            career_event=CareerEvent(person="Successor Designer", house="Maison Test", event="left", when=date(2024, 8, 1))),
    ])
    header = report_for(resolver, query(ResearchIntent.PERSON_PROFILE, ResearchTarget(director="Founder Designer")),
                        analysis).header
    assert [(e.when, e.text, e.highlight) for e in header.timeline] == [
        ("1994", "Joined Other House", False),
        ("1999", "Dismissed by Other House", True),
        ("2000–2015", "Maison Test · creative director", False),
        ("2024–present", "Maison Test · creative director", False),
    ]
    assert header.timeline[1].source_ids == ["S2"]
    assert header.context_label == "Houses covered" and header.context_values == ["Other House", "Maison Test"]


def test_period_and_overview_headers(resolver):
    period = report_for(resolver, query(ResearchIntent.BRAND_PERIOD,
                                        ResearchTarget(brand="Maison Test", year_from=2010, year_to=2022))).header
    assert period.subtitle == "2010–22"
    assert [(b.label, b.years) for b in period.tenures] == [
        ("Founder Designer", "2010–2015"), ("Successor Designer", "2021–2022")]
    overview = report_for(resolver, query(ResearchIntent.BRAND_OVERVIEW, ResearchTarget(brand="Maison Test"))).header
    assert [(e.when, e.text, e.highlight) for e in overview.timeline] == [  # the founder's return is its own cell
        ("2000–2015", "Founder Designer", False),
        ("2021–2024", "Successor Designer", False),
        ("2024–present", "Founder Designer", True),
    ]


def test_comparison_sides_and_uneven_years(resolver):
    research_query = query(ResearchIntent.COMPARISON, ResearchTarget(brand="Maison Test", director="Founder Designer"),
                           ResearchTarget(brand="Maison Test", director="Successor Designer"))
    header = report_for(resolver, research_query).header
    # Same surname on both sides: full names; the gap between the founder's two stints is not counted.
    assert [s.headline for s in header.sides] == ["Founder Designer", "Successor Designer"]
    assert [s.years for s in header.sides] == [18.0, 3.0] and header.uneven


def test_general_topic_context():
    research_query = query(ResearchIntent.GENERAL_TOPIC, topic="Luxury trends",
                           season_context=SeasonRef(season_type=SeasonType.SS, year=2027))
    header = build_header(research_query, [], AnalysisResult(), {})
    assert header.headline == "Luxury trends" and header.context_values == ["Spring/Summer 2027"]


# ---------------------------------------------------------- content-driven layout


def test_empty_sections_are_left_out_and_gaps_always_shown(resolver):
    analysis = AnalysisResult(claims=[web("C1", "Grey coats.", "Design Language", ["S1"])])
    report = report_for(resolver, query(ResearchIntent.COLLECTION, FW2010), analysis)
    titles = [(item["number"], item["title"]) for item in page_sections(report, report.header)]
    assert titles == [("01", "Design Language"), ("02", "Gaps & Conflicts")]


def test_images_and_comparison_only_with_content(resolver):
    report = report_for(resolver, query(ResearchIntent.COLLECTION, FW2010),
                        images=[image("https://img.invalid/a.jpg", status="unverified")])
    assert "Images" not in [item["title"] for item in page_sections(report)]
    report.images.append(image("https://img.invalid/b.jpg"))
    entry = next(item for item in page_sections(report) if item["title"] == "Images")
    assert entry["grid"] == "n1" and [i.image_url for i in entry["images"]] == ["https://img.invalid/b.jpg"]

    empty = Comparison(sides=["A", "B"], axes=[ComparisonAxis(axis="Silhouette",
                                                               cells=[ComparisonCell(side="A"), ComparisonCell(side="B")])])
    research_query = query(ResearchIntent.COMPARISON, ResearchTarget(brand="Maison Test"), ResearchTarget(brand="X"))
    assert "Side by side" not in [i["title"] for i in page_sections(report_for(resolver, research_query,
                                                                               comparison=empty))]


def test_tenure_lines_drawn_in_the_header_are_not_repeated(resolver):
    analysis = AnalysisResult(claims=[
        seed("C1", "Founder Designer: 2010–2015.", "Who led the house"),
        web("C2", "The founder was appointed in 2000.", "Who led the house", ["S1"]),
    ])
    report = report_for(resolver, query(ResearchIntent.BRAND_PERIOD,
                                        ResearchTarget(brand="Maison Test", year_from=2010, year_to=2022)), analysis)
    section = next(i for i in page_sections(report, report.header) if i["title"] == "Who led the house")["section"]
    assert [c.text for c in section.claims] == ["The founder was appointed in 2000."]


def test_render_html_escapes_text_and_shows_only_present_blocks(resolver):
    analysis = AnalysisResult(claims=[web("C1", "Looks <script>alert(1)</script> & coats.", "Design Language", ["S1"])])
    report = report_for(resolver, query(ResearchIntent.COLLECTION, FW2010), analysis,
                        images=[image("https://img.invalid/a.jpg"), image("https://img.invalid/b.jpg")])
    report.sources = [source("S1")]
    html = render_html(report, available_images={"https://img.invalid/a.jpg"})
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert 'string-set: runhead "Maison Test Fall/Winter 2010 — Collection report"' in html
    assert html.count('class="fact"') == 3 and "Venue" not in html
    assert '<img src="https://img.invalid/a.jpg"' in html and "Image not embedded: see Image credits." in html  # b was not fetched
    assert "timeline" not in html.split("</style>")[1] and "Uneven evidence" not in html
    assert ">S1<" in html and "How to read this report" in html


def test_render_html_comparison_table(resolver):
    research_query = query(ResearchIntent.COMPARISON, ResearchTarget(brand="Maison Test", director="Founder Designer"),
                           ResearchTarget(brand="Maison Test", director="Successor Designer"))
    summary = Claim(text="Long coats.", kind="interpretation", source_ids=["S1"], status="unverified", origin="ai")
    comparison = Comparison(sides=["a", "b"], axes=[ComparisonAxis(axis="Silhouette", cells=[
        ComparisonCell(side="a", keywords="long coats", summary=summary), ComparisonCell(side="b", keywords="wide shoulders", summary=summary)])])
    html = render_html(report_for(resolver, research_query, comparison=comparison))
    assert "<th>Founder Designer</th>" in html and "long coats" in html and "wide shoulders" in html
    assert "Uneven evidence" in html


def test_css_variables_and_sizes():
    css = resolve_css_variables(":root { --ink: #111; --f: \"A\", serif; }\np { color: var(--ink); font: 9pt var(--f); }")
    assert css.strip() == 'p { color: #111; font: 9pt "A", serif; }'
    assert hero_size("DIOR") == "size-xxl" and hero_size("LUXURY FASHION TRENDS") == "size-xl"
    assert sub_size("Fall/Winter 2010", side=True) == "sub-side-l"
    long_title = running_title(ResearchReport_stub(), ReportHeader(kind_label="Comparison", headline="x", sides=[
        SideHeader(label="a", headline="A" * 40), SideHeader(label="b", headline="B" * 40)]))
    assert len(long_title) <= 64 and long_title.endswith("…")


def ResearchReport_stub():
    from src.models.report import ResearchReport

    return ResearchReport(title="t", intent=ResearchIntent.COMPARISON)


# ------------------------------------------------------------- images + PDF


def test_fetch_images_in_memory_only_for_verified_images():
    def handler(request):
        url = str(request.url)
        if url.endswith("ok.jpg"):
            return httpx2.Response(200, content=b"\xff\xd8jpeg", headers={"content-type": "image/jpeg"})
        if url.endswith("page.jpg"):
            return httpx2.Response(200, content=b"<html>", headers={"content-type": "text/html"})
        return httpx2.Response(404)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    cache = fetch_images([image("https://img.invalid/ok.jpg"), image("https://img.invalid/page.jpg"),
                          image("https://img.invalid/missing.jpg"),
                          image("https://img.invalid/unverified.jpg", status="unverified")], client=client)
    assert cache == {"https://img.invalid/ok.jpg": (b"\xff\xd8jpeg", "image/jpeg")}


def test_write_pdf_with_embedded_and_missing_images(resolver, tmp_path):
    weasyprint_or_skip()
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (40, 60), (200, 0, 100)).save(buffer, "PNG")
    analysis = AnalysisResult(claims=[web("C1", "Grey coats.", "Design Language", ["S1"])])
    report = report_for(resolver, query(ResearchIntent.COLLECTION, FW2010), analysis,
                        images=[image("https://img.invalid/a.png"), image("https://img.invalid/b.png")])
    report.sources = [source("S1")]
    seen = []

    def fetch(images):
        seen.extend(i.image_url for i in images)
        return {"https://img.invalid/a.png": (buffer.getvalue(), "image/png")}

    path = pdf_module.write_pdf(report, tmp_path / "r.pdf", fetch=fetch)
    data = path.read_bytes()
    assert data.startswith(b"%PDF") and len(data) > 5000
    assert seen == ["https://img.invalid/a.png", "https://img.invalid/b.png"]
    import pypdfium2

    assert len(pypdfium2.PdfDocument(str(path))) >= 2  # content + references page


def test_memory_fetcher_never_opens_connections():
    weasyprint = weasyprint_or_skip()
    fetcher = pdf_module._memory_fetcher(weasyprint, {"https://img.invalid/a.png": (b"x", "image/png")})
    assert fetcher.fetch("https://img.invalid/a.png").headers["Content-Type"] == "image/png"
    with pytest.raises(ValueError, match="not fetched"):
        fetcher.fetch("https://example.com/other.png")


def test_default_pdf_path_is_in_gitignored_output():
    from src.models.report import ResearchReport

    path = default_pdf_path(ResearchReport(title="Maison Test · Fall/Winter 2010", intent=ResearchIntent.COLLECTION,
                                           as_of_date=AS_OF))
    assert path.parent.name == "output" and path.name == "maison-test-fall-winter-2010-20261203.pdf"
    assert "output/" in (Path(__file__).parents[1] / ".gitignore").read_text()


def test_cli_pdf_flag(resolver, monkeypatch, tmp_path, capsys):
    from src.graph.state import ResearchState

    report = report_for(resolver, query(ResearchIntent.COLLECTION, FW2010))
    state = ResearchState(raw_query="q", as_of_date=AS_OF, query=query(ResearchIntent.COLLECTION, FW2010),
                          report=report)
    written = {}
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "run_research", lambda raw, as_of=None: state)
    monkeypatch.setattr(pdf_module, "write_pdf", lambda r, path=None: written.setdefault("path", path) or Path("x"))
    assert cli.main(["q", "--pdf", str(tmp_path / "a.pdf")]) == 0
    assert written["path"] == tmp_path / "a.pdf"
    assert "PDF written" in capsys.readouterr().err


# ------------------------------------------------------------- bundled fonts


def test_bundled_fonts_exist_with_their_licences():
    import re

    css = (pdf_module.FONTS_DIR / "fonts.css").read_text(encoding="utf-8")
    urls = re.findall(r'url\("([^"]+)"\)', css)
    assert len(urls) == 11
    for url in urls:
        font = pdf_module.STATIC_DIR / url
        assert font.is_file(), url
        assert (font.parent / "OFL.txt").is_file(), f"licence missing next to {url}"
    for family in ("Barlow Condensed", "Barlow", "Instrument Serif"):
        assert f'font-family: "{family}"' in css


def test_type_scale_body_and_minimum_size():
    import re

    css = resolve_css_variables((pdf_module.TEMPLATES_DIR / "report_b" / "report.css").read_text(encoding="utf-8"))
    sizes = [float(v) for v in re.findall(r"(?:font-size:\s*|font:\s*(?:\d{3}\s+)?)(\d+(?:\.\d+)?)pt", css)]
    assert sizes and min(sizes) >= 8.5  # nothing smaller than 8.5pt (labels, citations, captions)
    assert re.search(r"html \{[^}]*font-size: 10\.5pt", css)  # body text
    assert '"Barlow"' in css and "font-stretch" not in css


def test_only_bundled_font_files_can_be_read():
    from src.reports.pdf import bundled_font

    font = pdf_module.FONTS_DIR / "barlow" / "Barlow-Regular.ttf"
    assert bundled_font(font.as_uri()) == font.resolve()
    root = pdf_module.ROOT
    for url in [
        (root / ".env").as_uri(),
        (pdf_module.FONTS_DIR / "barlow" / "OFL.txt").as_uri(),  # not a font
        pdf_module.FONTS_DIR.as_uri() + "/../../.env",  # path traversal
        "https://fonts.invalid/Barlow-Regular.ttf",
    ]:
        assert bundled_font(url) is None, url


def test_pdf_embeds_only_bundled_fonts(resolver, tmp_path):
    weasyprint_or_skip()
    import ctypes

    import pypdfium2
    from pypdfium2 import raw

    analysis = AnalysisResult(claims=[web("C1", "Grey coats — “narrow” · 42 looks.", "Design Language", ["S1"])],
                              interpretations=[SectionedClaim(claim_id="A1", section="Critical Analysis", claim=Claim(
                                  text="An AI paragraph.", kind="interpretation", source_ids=["S1"],
                                  status="unverified", origin="ai"))])
    report = report_for(resolver, query(ResearchIntent.COLLECTION, FW2010), analysis)
    report.sources = [source("S1")]
    path = pdf_module.write_pdf(report, tmp_path / "fonts.pdf", fetch=lambda images: {})
    names = set()
    for page in pypdfium2.PdfDocument(str(path)):
        for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT]):
            font = raw.FPDFTextObj_GetFont(obj.raw)
            size = raw.FPDFFont_GetBaseFontName(font, None, 0)
            buffer = ctypes.create_string_buffer(size)
            raw.FPDFFont_GetBaseFontName(font, buffer, size)
            names.add(buffer.value.decode().split("+", 1)[-1])
    assert names and all(name.startswith(("Barlow", "Instrument-Serif")) for name in names), names


def test_one_designer_at_two_houses_uses_the_houses_as_sides(resolver):
    research_query = query(ResearchIntent.COMPARISON, ResearchTarget(brand="Maison Test", director="Founder Designer"),
                           ResearchTarget(brand="Other House", director="Founder Designer"))
    header = report_for(resolver, research_query).header
    assert [s.headline for s in header.sides] == ["Maison Test", "Other House"]
