"""M8: Streamlit app — guided form, library, scope guard, progress, screen HTML, app smoke tests.

No network and no API calls: the LLM and search are fakes, the app runs in its default
"library & cache only" mode, and library entries live in a temporary folder.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from src.agents.query_parser import (
    OUT_OF_SCOPE,
    ExtractedTarget,
    QueryExtraction,
    parse_query,
)
from src.graph.workflow import WorkflowDeps, default_deps, run_research, stream_research
from src.models.analysis import AnalysisDraft, ClaimExtraction
from src.models.collection import ImageReference
from src.models.query import ResearchIntent, ResearchQuery, ResearchTarget, SeasonType
from src.models.report import ResearchReport
from src.reports.pdf import SCREEN_CSS, render_html
from src.resolvers.entity_resolver import EntityResolver, load_seed_file
from src.ui import library
from src.ui.forms import REPORT_TYPES, build_query, form_options
from src.ui.library import find_entry, load_entries, query_key, save_entry
from src.ui.view import CACHE_MISS, key_status, missed_cache, step_summary
from src.utils.source_utils import SourceClassifier

AS_OF = date(2026, 12, 3)
FIXTURE = Path(__file__).parent / "fixtures" / "maison_test.json"
ROOT = Path(__file__).parents[1]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("MODEL_FAST", "test-fast")
    monkeypatch.setenv("MODEL_SMART", "test-smart")
    for name in ("OPENAI_API_KEY", "TAVILY_API_KEY", "SERPER_API_KEY", "CACHE_MODE", "LLM_TEMPERATURE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def resolver():
    return EntityResolver(load_seed_file(FIXTURE))


@pytest.fixture
def options(resolver):
    return form_options(resolver, AS_OF)


# ---------------------------------------------------------------- guided form


def test_form_options_come_from_the_seed(options):
    assert options.houses == ["Maison Test"]
    assert options.designers_by_house["Maison Test"] == ["Founder Designer", "Successor Designer"]
    assert options.years_by_house["Maison Test"] == (2000, 2027)


def test_collection_form_builds_a_structured_query(options):
    result = build_query("Collection", AS_OF, options, house="Maison Test", season="Fall/Winter", year=2010,
                         line="Menswear")
    target = result.query.targets[0]
    assert (result.query.intent, result.label) == (ResearchIntent.COLLECTION, "Maison Test Fall/Winter 2010")
    assert (target.brand, target.season_type, target.season_year, target.line.value) == (
        "Maison Test", SeasonType.FW, 2010, "menswear")
    assert result.errors == result.warnings == []


@pytest.mark.parametrize(
    ("report_type", "fields", "intent"),
    [
        ("Designer", {"designer": "Founder Designer"}, ResearchIntent.PERSON_PROFILE),
        ("House", {"house": "Maison Test"}, ResearchIntent.BRAND_OVERVIEW),
        ("House in a period", {"house": "Maison Test", "year_from": 2010, "year_to": 2022}, ResearchIntent.BRAND_PERIOD),
        ("Designer at a house", {"house": "Maison Test", "designer": "Successor Designer"},
         ResearchIntent.BRAND_DIRECTOR_ERA),
        ("Trend", {"topic": "Quiet tailoring", "this_season": True}, ResearchIntent.GENERAL_TOPIC),
    ],
)
def test_every_report_type(options, report_type, fields, intent):
    result = build_query(report_type, AS_OF, options, **fields)
    assert result.errors == [] and result.query.intent == intent


def test_trend_this_season_is_resolved_from_the_date(options):
    query = build_query("Trend", AS_OF, options, topic="Quiet tailoring", this_season=True).query
    assert (query.season_context.season_type, query.season_context.year) == (SeasonType.SS, 2027)


@pytest.mark.parametrize(
    ("report_type", "fields", "message"),
    [
        ("Collection", {"house": "Maison Test", "season": "Fall/Winter"}, "Choose a year."),
        ("Designer", {}, "Choose a designer."),
        ("House in a period", {"house": "Maison Test", "year_from": 2020, "year_to": 2010}, "start before it ends"),
        ("Trend", {"topic": "   "}, "Choose a topic."),
    ],
)
def test_form_errors(options, report_type, fields, message):
    result = build_query(report_type, AS_OF, options, **fields)
    assert result.query is None and any(message in error for error in result.errors)


def test_form_warnings_do_not_block(options):
    early = build_query("Collection", AS_OF, options, house="Maison Test", season="Fall/Winter", year=1990)
    assert early.query and "starts in 2000" in early.warnings[0]
    other = build_query("House", AS_OF, options, house="Another House")
    assert other.query and "not in the tenure data" in other.warnings[0]
    era = build_query("Designer at a house", AS_OF, options, house="Maison Test", designer="Someone Else")
    assert era.query and "flag a conflict" in era.warnings[0]


# --------------------------------------------------------------------- library


def report(title="Maison Test · Fall/Winter 2010") -> ResearchReport:
    return ResearchReport(title=title, intent=ResearchIntent.COLLECTION, as_of_date=AS_OF)


def collection_query(as_of=AS_OF, brand="Maison Test", year=2010, raw="q") -> ResearchQuery:
    return ResearchQuery(raw_query=raw, intent=ResearchIntent.COLLECTION, as_of_date=as_of, targets=[
        ResearchTarget(brand=brand, season_type=SeasonType.FW, season_year=year)])


def test_query_key_ignores_date_wording_and_case():
    assert query_key(collection_query()) == query_key(collection_query(as_of=date(2027, 1, 1), brand="maison  test",
                                                                       raw="other words"))
    assert query_key(collection_query()) != query_key(collection_query(year=2011))
    resolved = collection_query()
    resolved.targets[0].resolved_director_ids = ["founder"]  # resolver output is not part of the question
    assert query_key(resolved) == query_key(collection_query())


def test_library_round_trip(tmp_path):
    path = save_entry(collection_query(raw="Maison Test FW2010"), report(), runs_dir=tmp_path)
    (tmp_path / "broken.json").write_text("{not json")
    entries = load_entries(tmp_path)
    assert [e.label for e in entries] == ["Maison Test FW2010"] and path.name.startswith("maison-test-fw2010-")
    assert find_entry(collection_query(as_of=date(2027, 5, 1)), entries).report.title == report().title
    assert find_entry(collection_query(year=2012), entries) is None
    saved = json.loads(path.read_text())
    assert set(saved) == {"key", "label", "saved_at", "query", "report"}  # report data only, no files


# ------------------------------------------------------- workflow: form + scope


def target_extraction(**fields) -> ExtractedTarget:
    return ExtractedTarget(**{**dict.fromkeys(ExtractedTarget.model_fields), **fields})


class FakeLLM:
    def __init__(self, in_scope=True):
        self.in_scope = in_scope
        self.calls: list = []

    def parse(self, **kwargs):
        schema = kwargs["schema"]
        self.calls.append(schema.__name__)
        if schema is QueryExtraction:
            return QueryExtraction(in_scope=self.in_scope, intent="general_topic", targets=[],
                                   topic=kwargs["user_input"], comparison_axes=[], relative_time_text=None)
        if schema in (ClaimExtraction, AnalysisDraft):
            return schema.model_validate({"claims": [], "paragraphs": []})
        raise AssertionError(schema)


class FakeSearch:
    name = "fake"

    def __init__(self):
        self.queries: list[str] = []

    def search(self, query, max_results=5, include_domains=None, exclude_domains=None):
        self.queries.append(query)
        return []


def deps(resolver, llm, search):
    return WorkflowDeps(llm=llm, search=search, resolver=resolver, classifier=SourceClassifier(brands=resolver.seed.brands))


def test_form_query_skips_the_llm_parser(resolver):
    llm, search = FakeLLM(), FakeSearch()
    state = run_research("Maison Test FW2010", deps=deps(resolver, llm, search), query=collection_query())
    assert "QueryExtraction" not in llm.calls
    assert state.query.targets[0].resolved_director_ids == ["founder"] and state.report is not None


def test_stream_research_reports_every_step(resolver):
    steps = [node for node, _, _ in stream_research("q", deps=deps(resolver, FakeLLM(), FakeSearch()),
                                                    query=collection_query())]
    assert steps[:3] == ["query_parser", "entity_resolver", "research_planner"]
    assert steps[-3:] == ["fashion_analysis", "image_research", "report_generator"]  # images after the analysis


def test_out_of_scope_question_searches_nothing(resolver):
    llm, search = FakeLLM(in_scope=False), FakeSearch()
    result = parse_query("Write me a poem about the sea", as_of=AS_OF, llm=llm, resolver=resolver)
    assert result.query is None and result.errors == [OUT_OF_SCOPE]
    state = run_research("Write me a poem about the sea", as_of=AS_OF, deps=deps(resolver, llm, search))
    assert state.report is None and search.queries == [] and OUT_OF_SCOPE in state.errors


def test_app_mode_overrides_cache_mode(monkeypatch):
    monkeypatch.setenv("CACHE_MODE", "read_write")
    assert default_deps(mode="read_only").search.cache.mode == "read_only"


# ----------------------------------------------------------------------- view


def test_step_summaries(resolver):
    states = {node: state for node, _, state in stream_research(
        "q", deps=deps(resolver, FakeLLM(), FakeSearch()), query=collection_query())}
    assert step_summary("query_parser", states["query_parser"]) == "collection report"
    assert step_summary("entity_resolver", states["entity_resolver"]) == "Founder Designer"
    assert step_summary("research_planner", states["research_planner"]).startswith("1 task(s)")
    assert "rejected" in step_summary("evidence_validator", states["evidence_validator"])
    assert step_summary("image_research", states["image_research"]).startswith("Image search is disabled")
    assert "sourced claim" in step_summary("fashion_analysis", states["fashion_analysis"])


def test_key_status_never_exposes_values(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
    status = key_status()
    assert status == {"OpenAI": True, "Tavily (search)": False, "Serper (images)": False}
    assert "sk-secret-value" not in json.dumps(status)


def test_missed_cache():
    from src.graph.state import ResearchState

    assert missed_cache(ResearchState(raw_query="q", as_of_date=AS_OF, errors=[f"web_research: x: {CACHE_MISS}"]))
    assert not missed_cache(ResearchState(raw_query="q", as_of_date=AS_OF, errors=["other"]))


def test_screen_html_embeds_fonts_and_falls_back_for_images():
    image = ImageReference(image_id="I1", image_url="https://img.invalid/a.jpg", source_url="https://p.invalid/a",
                           caption="c", verification_status="verified", verification_reason="r", subject="s")
    bad = image.model_copy(update={"image_id": "I2", "image_url": "javascript:alert(1)",
                                   "source_url": "javascript:alert(2)"})
    from src.models.report import ReportSection

    html = render_html(ResearchReport(title="T", intent=ResearchIntent.COLLECTION, as_of_date=AS_OF,
                                      sections=[ReportSection(title="Visual Research")], images=[image, bad]),
                       screen=True)
    assert "data:font/ttf;base64," in html and 'url("fonts/' not in html
    assert SCREEN_CSS.strip() in html
    assert '<img src="https://img.invalid/a.jpg"' in html and "onerror=" in html
    assert 'src="javascript:' not in html and 'href="javascript:' not in html


# -------------------------------------------------------------- the app itself


@pytest.fixture
def app(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(library, "RUNS_DIR", tmp_path)
    monkeypatch.chdir(ROOT)
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)


def test_app_starts_in_cache_only_mode(app):
    app.run()
    assert not app.exception
    assert app.radio[0].value.startswith("Library & cache only")
    assert [tab.label for tab in app.tabs][:3] == ["Guided", "Library", "Free question"]
    assert app.button(key="free-run").disabled  # free questions only in live mode


def test_app_opens_a_library_report_without_research(app, tmp_path, monkeypatch):
    query = ResearchQuery(raw_query="Dior Fall/Winter 2016", intent=ResearchIntent.COLLECTION, as_of_date=AS_OF,
                          targets=[ResearchTarget(brand="Dior", season_type=SeasonType.FW, season_year=2016)])
    save_entry(query, report("Dior · Fall/Winter 2016"), runs_dir=tmp_path)
    from src.graph import workflow

    monkeypatch.setattr(workflow, "stream_research", lambda *a, **k: pytest.fail("no research expected"))
    app.run()
    app.number_input[0].set_value(2016).run()
    assert any("Ready in the library" in s.value for s in app.success)
    app.button(key="guided-run").click().run()
    assert not app.exception
    assert [h.value for h in app.header] == ["Dior · Fall/Winter 2016"]


def test_saved_at_is_shown_in_library_tab(app, tmp_path):
    save_entry(collection_query(raw="Maison Test FW2010"), report(), runs_dir=tmp_path)
    app.run()
    assert any("Maison Test FW2010" in m.value for m in app.markdown)
    assert any(f"{datetime.now(UTC):%d.%m.%Y}" in c.value for c in app.caption)


def test_the_app_does_not_offer_comparisons(app, tmp_path):
    """User, 2026-12-08: designers, houses and collections; no "vs" in the form or the library."""
    assert ResearchIntent.COMPARISON not in REPORT_TYPES.values()
    sides = [ResearchTarget(brand="Maison Test", director=d) for d in ("Founder Designer", "Successor Designer")]
    save_entry(ResearchQuery(raw_query="Founder vs Successor", intent=ResearchIntent.COMPARISON, targets=sides,
                             as_of_date=AS_OF), report(), tmp_path)
    save_entry(collection_query(raw="Maison Test FW2010"), report(), tmp_path)
    app.run()
    assert not app.exception
    shown = " ".join(m.value for m in app.markdown)
    assert "Maison Test FW2010" in shown and "Founder vs Successor" not in shown


def test_hide_photos_for_sharing(app, tmp_path):
    """Photos belong to their publishers: the shared copy has none, the saved report keeps its links."""
    from src.models.report import ReportSection
    from src.reports.pdf import without_photos

    photo = ImageReference(image_id="I1", image_url="https://img.invalid/a.jpg", source_url="https://press.invalid/a",
                           caption="c", verification_status="verified", verification_reason="r", subject="A look")
    full = report().model_copy(update={"images": [photo], "sections": [ReportSection(title="Visual Research")]})
    assert "img.invalid" in render_html(full, screen=True)
    html = render_html(without_photos(full), screen=True)
    assert "img.invalid" not in html and "Image credits" not in html and full.images == [photo]

    save_entry(collection_query(), full, tmp_path)
    app.run()
    app.button(key="library-0").click().run()
    app.checkbox(key="hide-photos").check().run()
    assert not app.exception
