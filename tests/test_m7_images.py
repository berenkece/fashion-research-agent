"""M7: image search (Serper), fallback chains, D9 verification, report rendering.

No network: Serper goes through an httpx2 MockTransport, the workflow uses a fake
image provider. Verification fixtures use the fictional Maison Test house and
`.invalid` domains; the real seed only drives which queries a chain plans.
"""

import json
from datetime import date
from pathlib import Path

import httpx2
import pytest

from src import cli
from src.agents import images as images_module
from src.agents.images import MAX_IMAGES, run_image_research, verify_image
from src.agents.query_parser import ExtractedTarget, QueryExtraction, resolve_targets
from src.agents.report_generator import render_markdown
from src.agents.research_planner import plan_research
from src.config import ConfigError
from src.graph.workflow import WorkflowDeps, default_deps, run_research
from src.models.analysis import AnalysisDraft, ClaimExtraction
from src.models.query import ResearchIntent, ResearchQuery, ResearchTarget, SeasonType
from src.reports.registry import REPORT_SPECS, VISUAL
from src.resolvers.entity_resolver import EntityResolver, load_seed_file
from src.tools.cache import Cache, CachedImageProvider
from src.tools.image_search import (
    SERPER_IMAGES_URL,
    ImageResult,
    ImageSearchError,
    SerperImageProvider,
    make_image_provider,
)
from src.utils.source_utils import (
    BlockRules,
    SourceClassifier,
    SourceTierConfig,
    TierEntry,
)

AS_OF = date(2026, 11, 30)
FIXTURE = Path(__file__).parent / "fixtures" / "maison_test.json"
TIERS = SourceTierConfig(
    tier_1=[TierEntry(publisher="Press One", domains=["press-one.invalid"])],
    tier_2=[TierEntry(publisher="Press Two", domains=["press-two.invalid"])],
    blocked=BlockRules(platforms=["social"]),
)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setenv("MODEL_FAST", "test-fast-model")
    monkeypatch.setenv("MODEL_SMART", "test-smart-model")
    for name in ("LLM_TEMPERATURE", "OPENAI_API_KEY", "TAVILY_API_KEY", "SERPER_API_KEY", "CACHE_MODE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def maison():
    return EntityResolver(load_seed_file(FIXTURE))


@pytest.fixture(scope="module")
def seed():
    return EntityResolver()


def classifier(resolver) -> SourceClassifier:
    return SourceClassifier(TIERS, brands=resolver.seed.brands)


def plan_for(resolver, intent, *targets, **query_fields):
    query = ResearchQuery(raw_query="q", intent=intent, targets=list(targets), as_of_date=AS_OF, **query_fields)
    return plan_research(query, resolve_targets(query, resolver), resolver)


def image(url, page, title) -> ImageResult:
    return ImageResult(image_url=url, source_url=page, title=title, provider="fake")


class FakeImages:
    name = "fake"

    def __init__(self, responder):
        self.responder = responder
        self.queries: list[str] = []

    def search(self, query, max_results=10):
        self.queries.append(query)
        found = self.responder(query)
        if isinstance(found, Exception):
            raise found
        return found


# ------------------------------------------------------------------ Serper


def serper(handler, key="serper-test") -> SerperImageProvider:
    return SerperImageProvider(api_key=key, client=httpx2.Client(transport=httpx2.MockTransport(handler)))


def test_serper_request_and_parsing():
    seen = {}

    def handler(request):
        seen.update(url=str(request.url), key=request.headers["X-API-KEY"], body=json.loads(request.content))
        return httpx2.Response(200, json={"images": [
            {"title": "Page A", "imageUrl": "https://img.invalid/a.jpg", "link": "https://press-one.invalid/a",
             "source": "Press One", "imageWidth": 800, "imageHeight": "1200"},
            {"title": "no image", "imageUrl": "", "link": "https://press-one.invalid/b"},
            {"title": "no page", "imageUrl": "https://img.invalid/c.jpg"},
        ]})

    results = serper(handler).search("Maison Test Fall 2010", max_results=5)
    assert seen == {"url": SERPER_IMAGES_URL, "key": "serper-test", "body": {"q": "Maison Test Fall 2010", "num": 5}}
    assert [(r.image_url, r.source_url, r.width, r.height) for r in results] == [
        ("https://img.invalid/a.jpg", "https://press-one.invalid/a", 800, 1200)
    ]


@pytest.mark.parametrize("response", [httpx2.Response(401), httpx2.Response(200, content=b"not json")])
def test_serper_errors(response):
    with pytest.raises(ImageSearchError):
        serper(lambda request: response).search("q")


def test_missing_key_disables_images(monkeypatch):
    with pytest.raises(ConfigError):
        make_image_provider()
    deps = default_deps()
    assert deps.images is None and "SERPER_API_KEY" in deps.images_unavailable
    monkeypatch.setenv("CACHE_MODE", "read_only")
    assert isinstance(default_deps().images, CachedImageProvider)


def test_image_cache(tmp_path):
    inner = FakeImages(lambda q: [image("https://img.invalid/1.jpg", "https://press-one.invalid/1", "t")])
    cached = CachedImageProvider(inner, Cache(tmp_path / "c.sqlite"), "fake")
    cached.search("q", 10)
    assert cached.search("q", 10)[0].image_url == "https://img.invalid/1.jpg"
    assert inner.queries == ["q"]
    offline = CachedImageProvider(None, Cache(tmp_path / "c.sqlite", mode="read_only"), "fake")
    assert offline.search("q", 10)
    with pytest.raises(ImageSearchError):
        offline.search("other", 10)


# ----------------------------------------------------- chains (agreed order)


def chain_of(plan, index=0):
    return [(step.level, step.subject, step.query) for step in plan.image_chains[index].steps]


def test_collection_chain_collection_then_designers_then_house(seed):
    plan = plan_for(seed, ResearchIntent.COLLECTION,
                    ResearchTarget(brand="Dior", season_type=SeasonType.FW, season_year=2016))
    assert chain_of(plan) == [
        (0, "Dior · Fall/Winter 2016 · womenswear ready-to-wear", "Christian Dior Fall 2016 Ready-to-Wear runway look"),
        (1, "Lucie Meier & Serge Ruffieux", "Lucie Meier Serge Ruffieux fashion designer"),
        (2, "Dior", "Dior fashion house"),
    ]
    steps = plan.image_chains[0].steps
    assert steps[0].seasons == [SeasonType.FW] and steps[0].season_year == 2016 and steps[0].fallback_note is None
    assert steps[0].excluded_terms == {"Dior Homme": "menswear", "Dior Men": "menswear"}
    assert steps[1].fallback_note.startswith("Not from this collection")


def roles(plan):
    return [(step.role, step.subject) for step in plan.image_chains[0].steps]


def test_era_period_person_and_house_chains(seed):
    """User, 2026-12-04: one image of the person or the house first, then designs."""
    era = plan_for(seed, ResearchIntent.BRAND_DIRECTOR_ERA, ResearchTarget(brand="Dior", director="Jonathan Anderson"))
    assert roles(era) == [("identity", "Jonathan Anderson"), ("identity", "Dior"),
                          ("design", "Jonathan Anderson at Dior")]

    period = plan_for(seed, ResearchIntent.BRAND_PERIOD, ResearchTarget(brand="Dior", year_from=1990, year_to=1999))
    assert roles(period) == [("identity", "Dior"), ("design", "Dior 1990s")]
    assert (period.image_chains[0].steps[1].year_from, period.image_chains[0].steps[1].year_to) == (1990, 1999)

    person = plan_for(seed, ResearchIntent.PERSON_PROFILE, ResearchTarget(director="Jonathan Anderson"))
    assert roles(person) == [("identity", "Jonathan Anderson"), ("identity", "Loewe"), ("identity", "Dior"),
                             ("design", "Jonathan Anderson runway")]

    house = plan_for(seed, ResearchIntent.BRAND_OVERVIEW, ResearchTarget(brand="Dior"))
    assert roles(house) == [("identity", "Dior"), ("design", "Dior runway")]
    assert all(step.fallback_note is None for step in house.image_chains[0].steps)


def test_comparison_has_one_chain_per_side_and_topic_one_step(seed):
    comparison = plan_for(seed, ResearchIntent.COMPARISON, ResearchTarget(brand="Dior", director="John Galliano"),
                          ResearchTarget(brand="Dior", director="Jonathan Anderson"))
    assert [chain.label for chain in comparison.image_chains] == ["Dior · John Galliano", "Dior · Jonathan Anderson"]
    topic = plan_for(seed, ResearchIntent.GENERAL_TOPIC, topic="Couture")
    assert len(topic.image_chains) == 1 and len(topic.image_chains[0].steps) == 1


# ------------------------------------------------------------ verification (D9)


def fw2010_plan(maison):
    return plan_for(maison, ResearchIntent.COLLECTION,
                    ResearchTarget(brand="Maison Test", season_type=SeasonType.FW, season_year=2010))


@pytest.mark.parametrize(
    ("page", "title", "status"),
    [
        ("https://press-one.invalid/shows/fall-2010", "Maison Test Fall 2010 Ready-to-Wear", "verified"),
        ("https://press-two.invalid/a", "Maison Test Fall/Winter 2010 runway", "verified"),
        ("https://blog.invalid/a", "Maison Test Fall 2010 Ready-to-Wear", "unverified"),  # tier 3
        ("https://press-one.invalid/a", "Maison Test runway", "unverified"),  # no season named
        ("https://press-one.invalid/a", "Maison Test Spring 2010 Ready-to-Wear", "unverified"),  # other season
        ("https://press-one.invalid/a", "Fall 2010 Ready-to-Wear", "unverified"),  # no brand
        ("https://www.social.ca/p/1", "Maison Test Fall 2010", "blocked"),
    ],
)
def test_verify_collection_image(maison, page, title, status):
    step = fw2010_plan(maison).image_chains[0].steps[0]
    found, reason, _, _ = verify_image(image("https://img.invalid/x.jpg", page, title), step, classifier(maison))
    assert found == status, reason


def test_verify_period_image(maison):
    steps = plan_for(maison, ResearchIntent.BRAND_PERIOD,
                     ResearchTarget(brand="Maison Test", year_from=2010, year_to=2015)).image_chains[0].steps
    step = next(s for s in steps if s.role == "design")
    ok = image("https://img.invalid/1.jpg", "https://press-one.invalid/a", "Maison Test in 2012")
    out = image("https://img.invalid/2.jpg", "https://press-one.invalid/b", "Maison Test in 2019")
    assert verify_image(ok, step, classifier(maison))[0] == "verified"
    assert verify_image(out, step, classifier(maison))[0] == "unverified"


# ------------------------------------------------------------- running chains


def test_chain_stops_at_the_first_verified_step(maison):
    provider = FakeImages(lambda q: [
        image("https://img.invalid/1.jpg", "https://press-one.invalid/fall-2010", "Maison Test Fall 2010 runway"),
        image("https://img.invalid/2.jpg", "https://blog.invalid/a", "Maison Test Fall 2010"),
    ])
    images, gaps, errors = run_image_research(fw2010_plan(maison), provider, classifier(maison))
    assert len(provider.queries) == 1 and gaps == [] and errors == []
    assert [(i.image_id, i.verification_status) for i in images] == [("I1", "verified"), ("I2", "unverified")]
    assert images[0].fallback_note is None and images[0].source_publisher == "Press One"


def test_fallback_to_the_next_key(maison):
    def responder(query):
        if "runway look" in query:  # the collection: only unverifiable pages
            return [image("https://img.invalid/1.jpg", "https://blog.invalid/a", "Maison Test Fall 2010")]
        if "fashion designer" in query:
            return [image("https://img.invalid/2.jpg", "https://press-two.invalid/p", "Founder Designer portrait")]
        return [image("https://img.invalid/3.jpg", "https://press-one.invalid/h", "Maison Test house")]

    provider = FakeImages(responder)
    images, gaps, _ = run_image_research(fw2010_plan(maison), provider, classifier(maison))
    verified = [i for i in images if i.verification_status == "verified"]
    assert len(provider.queries) == 2  # the house step was never needed
    assert [(i.subject, i.fallback_note) for i in verified] == [
        ("Founder Designer", "Not from this collection: Founder Designer, its designer(s) of record.")
    ]
    assert gaps == []


def test_no_verified_image_anywhere_is_a_gap_and_errors_do_not_stop_the_chain(maison):
    def responder(query):
        if "fashion designer" in query:
            return ImageSearchError("quota")
        return [image("https://img.invalid/1.jpg", "https://blog.invalid/a", "Maison Test")]

    images, gaps, errors = run_image_research(fw2010_plan(maison), FakeImages(responder), classifier(maison))
    assert all(i.verification_status == "unverified" for i in images)
    label = "Maison Test · Fall/Winter 2010 · womenswear ready-to-wear"
    assert gaps == [f"No verified image found for {label} (D9), including fallbacks."]
    assert errors == ["image_research: 'Founder Designer fashion designer': quota"]


def test_caps_dedupe_and_one_per_side(maison):
    plan = plan_for(maison, ResearchIntent.COMPARISON, ResearchTarget(brand="Maison Test", director="Founder Designer"),
                    ResearchTarget(brand="Maison Test", director="Successor Designer"))

    def responder(query):
        who = "Founder Designer" if "Founder" in query else "Successor Designer"
        shared = image("https://img.invalid/shared.jpg", "https://press-one.invalid/s", f"{who} at Maison Test")
        own = [image(f"https://img.invalid/{who[0]}{n}.jpg", f"https://press-one.invalid/{who[0]}{n}",
                     f"{who} at Maison Test") for n in range(10)]
        return [shared, *own]

    images, _, _ = run_image_research(plan, FakeImages(responder), classifier(maison))
    verified = [i for i in images if i.verification_status == "verified"]
    assert len(verified) == MAX_IMAGES
    assert [i.target for i in verified].count("Maison Test · Successor Designer") == MAX_IMAGES // 2
    assert len({i.image_url for i in images}) == len(images)  # the shared image appears once


# --------------------------------------------------------------- graph + report


def fake_llm(extraction):
    class LLM:
        def parse(self, **kwargs):
            schema = kwargs["schema"]
            if schema is QueryExtraction:
                return extraction
            return schema.model_validate({"claims": [], "paragraphs": []}) if schema in (
                ClaimExtraction, AnalysisDraft) else schema.model_validate({"axes": []})

    return LLM()


def extraction(intent, **target):
    fields = {**dict.fromkeys(ExtractedTarget.model_fields), **target}
    return QueryExtraction(in_scope=True, intent=intent, targets=[ExtractedTarget(**fields)], topic=None,
                           comparison_axes=[],
                           relative_time_text=None)


def run(maison, images=None, unavailable="SERPER_API_KEY is not set"):
    deps = WorkflowDeps(llm=fake_llm(extraction("collection", brand="Maison Test", season_text="FW2010")),
                        search=None, resolver=maison, classifier=classifier(maison), search_unavailable="no key",
                        images=images, images_unavailable=None if images else unavailable)
    return run_research("Maison Test FW2010", as_of=AS_OF, deps=deps)


def test_report_shows_verified_images_with_source_and_fallback_note(maison):
    def responder(query):
        if "runway look" in query:
            return [image("https://img.invalid/c.jpg", "https://blog.invalid/c", "Maison Test Fall 2010")]
        return [image("https://img.invalid/d.jpg", "https://press-two.invalid/d", "Founder Designer [portrait]")]

    state = run(maison, FakeImages(responder))
    text = render_markdown(state.report)
    assert "![Founder Designer — Founder Designer (portrait)](https://img.invalid/d.jpg)" in text
    assert "*Founder Designer* · Source: [Press Two](https://press-two.invalid/d) · tier 2 · verified:" in text
    assert "> Not from this collection: Founder Designer, its designer(s) of record." in text
    assert "1 unverified image candidate(s) not shown" in text
    assert "https://img.invalid/c.jpg" not in text
    assert len(state.report.images) == 2


def test_without_serper_the_report_says_so(maison):
    state = run(maison)
    assert state.report.images == []
    note = "Image search is disabled: SERPER_API_KEY is not set."
    assert note in state.report.gaps_and_conflicts
    assert f"## {VISUAL}\n\n*{note}*" in render_markdown(state.report)
    assert not any("image" in error for error in state.errors)


def test_every_report_type_has_visual_research():
    for spec in REPORT_SPECS.values():
        assert VISUAL in spec.sections


def test_trace_lists_images(maison, monkeypatch, capsys):
    provider = FakeImages(lambda q: [image("https://img.invalid/1.jpg", "https://press-one.invalid/fall-2010",
                                           "Maison Test Fall 2010 runway")])
    state = run(maison, provider)
    monkeypatch.setattr(cli, "run_research", lambda raw, as_of=None: state)
    cli.main(["x", "--trace"])
    assert "Images: 1 verified, 0 unverified" in capsys.readouterr().out


def test_images_module_has_no_house_names():
    text = Path(images_module.__file__).read_text(encoding="utf-8").casefold()
    for name in ("dior", "loewe", "galliano", "anderson", "chanel", "pinterest"):
        assert name not in text


# ------------------------------------------------- design images (2026-12-04)


def named_claims(*items):
    from src.models.analysis import AnalysisResult, SectionedClaim
    from src.models.collection import Claim

    return AnalysisResult(claims=[
        SectionedClaim(claim_id=f"C{n}", section="Key collections", claim=Claim(
            text="t", kind="fact", source_ids=["S1"], status="verified"), collection_house=house,
            collection_season=season)
        for n, (house, season) in enumerate(items, start=1)
    ])


def test_collection_steps_from_the_claims(maison):
    from src.agents.images import collection_steps

    query = ResearchQuery(raw_query="q", intent=ResearchIntent.PERSON_PROFILE, as_of_date=AS_OF,
                          targets=[ResearchTarget(director="Founder Designer")])
    analysis = named_claims(("Maison Test", "Spring 2012"), ("Maison Test", "Fall 2010 Couture"),
                            ("Maison Test", "Fall 2010 couture"), ("Other House", "Resort 2015"), (None, "1990s"))
    steps = collection_steps(analysis, query, maison)[0]
    assert [(s.subject, s.query) for s in steps] == [  # most named first; "1990s" has no season: skipped
        ("Maison Test Haute Couture Fall/Winter 2010", "Maison Test Fall 2010 Couture runway look"),
        ("Maison Test Spring/Summer 2012", "Maison Test Spring 2012 Ready-to-Wear runway look"),
        ("Other House Resort 2015", "Other House Resort 2015 runway look"),
    ]
    assert steps[0].seasons == [SeasonType.COUTURE_FW] and steps[0].season_year == 2010


def test_identity_first_then_named_collections(maison):
    query = ResearchQuery(raw_query="q", intent=ResearchIntent.PERSON_PROFILE, as_of_date=AS_OF,
                          targets=[ResearchTarget(director="Founder Designer")])
    plan = plan_for(maison, ResearchIntent.PERSON_PROFILE, ResearchTarget(director="Founder Designer"))
    from src.agents.images import collection_steps

    named = collection_steps(named_claims(("Maison Test", "Fall 2010")), query, maison)

    def responder(q):
        if "fashion designer" in q:  # portrait
            return [image("https://img.invalid/p1.jpg", "https://press-one.invalid/p", "Founder Designer portrait"),
                    image("https://img.invalid/p2.jpg", "https://press-one.invalid/p2", "Founder Designer at home")]
        if "Fall 2010" in q:
            return [image(f"https://img.invalid/c{n}.jpg", f"https://press-two.invalid/c{n}",
                          "Maison Test Fall 2010 Ready-to-Wear") for n in range(5)]
        return [image(f"https://img.invalid/r{n}.jpg", f"https://press-one.invalid/r{n}",
                      "Founder Designer runway look") for n in range(5)]

    provider = FakeImages(responder)
    images, gaps, _ = run_image_research(plan, provider, classifier(maison), named)
    verified = [i for i in images if i.verification_status == "verified"]
    assert verified[0].subject == "Founder Designer"  # one identity image, first
    assert [i.subject for i in verified[1:3]] == ["Maison Test Fall/Winter 2010"] * 2  # PER_COLLECTION
    assert all(i.subject == "Founder Designer runway" for i in verified[3:])
    assert len(verified) == MAX_IMAGES and gaps == []
    assert sum(1 for i in verified if i.subject == "Founder Designer") == 1


def test_person_spec_puts_design_before_career():
    sections = REPORT_SPECS[ResearchIntent.PERSON_PROFILE].sections
    assert sections.index("Inspirations & point of view") < sections.index("Design signature") < sections.index("Career in brief")
    assert "Perspectives" in sections
    for intent in (ResearchIntent.BRAND_PERIOD, ResearchIntent.BRAND_DIRECTOR_ERA, ResearchIntent.BRAND_OVERVIEW):
        assert "Perspectives" in REPORT_SPECS[intent].analysis_sections


def test_career_section_is_short_and_keeps_conflicts():
    """User, 2026-12-08: the career stays short; the report is about the work."""
    from src.agents.report_generator import _content_section
    from src.models.analysis import AnalysisResult, SectionedClaim
    from src.models.collection import Claim

    statuses = ["unverified", "verified", "single_source", "conflicting", "verified"]
    analysis = AnalysisResult(claims=[
        SectionedClaim(claim_id=f"C{n}", section="Career in brief", claim=Claim(
            text=f"t{n}", kind="fact", source_ids=["S1"], status=status, origin="web"))
        for n, status in enumerate(statuses, start=1)
    ])
    shown = {c.text for c in _content_section("Career in brief", analysis, limit=2).claims}
    assert shown == {"t2", "t5", "t4"}  # the two best sourced, plus the conflict
    assert len(_content_section("Career in brief", analysis).claims) == 5
