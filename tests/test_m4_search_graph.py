"""M4: source tiers, search provider, cache, planner, validator, graph, CLI.

No network: the LLM and search are fakes; Tavily is exercised through an
httpx2 MockTransport. Search results in graph tests use fictional `.invalid`
domains and are fixtures, not real articles.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx2
import pytest

from src import cli
from src.agents import research_planner, researcher, validator
from src.agents.query_parser import (
    ExtractedTarget,
    QueryExtraction,
    parse_query,
    resolve_targets,
)
from src.agents.research_planner import plan_research
from src.agents.validator import validate_evidence
from src.config import ConfigError, cache_mode
from src.graph import workflow
from src.graph.workflow import (
    WorkflowDeps,
    build_graph,
    default_deps,
    run_research,
)
from src.llm.client import LLMError
from src.models.research import ResearchPlan, RetrievedResult, SearchTask
from src.resolvers.entity_resolver import EntityResolver, load_seed_file
from src.tools.cache import Cache, CachedSearchProvider, CachedStructuredLLM
from src.tools.web_search import (
    TAVILY_URL,
    SearchError,
    SearchResult,
    TavilySearchProvider,
    make_search_provider,
)
from src.utils.source_utils import (
    BlockRules,
    SourceClassifier,
    SourceTierConfig,
    TierEntry,
    load_tier_config,
    url_key,
)

AS_OF = date(2026, 11, 30)
FIXTURE = Path(__file__).parent / "fixtures" / "maison_test.json"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)  # never read the real .env in tests
    monkeypatch.setenv("MODEL_FAST", "test-fast-model")
    for name in ("LLM_TEMPERATURE", "OPENAI_API_KEY", "TAVILY_API_KEY", "SEARCH_PROVIDER", "CACHE_MODE"):
        monkeypatch.delenv(name, raising=False)


# -------------------------------------------------------------------- helpers


def target(**fields) -> ExtractedTarget:
    return ExtractedTarget(**{**dict.fromkeys(ExtractedTarget.model_fields), **fields})


def extraction(intent, *targets, topic=None, relative=None) -> QueryExtraction:
    return QueryExtraction(in_scope=True, intent=intent, targets=list(targets), topic=topic, comparison_axes=[],
                           relative_time_text=relative)


EXTRACTIONS = {
    "Dior Fall/Winter 2007": extraction("collection", target(brand="Dior", season_text="Fall/Winter 2007")),
    "Dior Fall 2027": extraction("collection", target(brand="Dior", season_text="Fall 2027")),
    "Dior Pre-Fall 2027": extraction("collection", target(brand="Dior", season_text="Pre-Fall 2027")),
    "Who is John Galliano?": extraction("person_profile", target(director="John Galliano")),
    "What was Dior like in the 1990s?": extraction("brand_period", target(brand="Dior", period_text="the 1990s")),
    "Galliano Dior vs Anderson Dior": extraction(
        "comparison", target(brand="Dior", director="Galliano"), target(brand="Dior", director="Anderson")
    ),
    "Luxury fashion trends this season": extraction("general_topic", topic="Luxury fashion trends", relative="this season"),
    "Maison Test FW2010": extraction("collection", target(brand="Maison Test", season_text="FW2010")),
    "Founder Designer at Maison Test": extraction(
        "brand_director_era", target(brand="Maison Test", director="Founder Designer")
    ),
}


class FakeLLM:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.calls: list[dict] = []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        if kwargs["schema"] is not QueryExtraction:
            # M5 analysis steps: these M4 tests check the search layer, so nothing is extracted.
            return kwargs["schema"].model_validate({"claims": [], "paragraphs": []})
        return kwargs["schema"].model_validate(EXTRACTIONS[kwargs["user_input"]].model_dump())


def result(url, title="Fixture page", content="", score=0.5, published=None) -> SearchResult:
    return SearchResult(title=title, url=url, content=content, score=score, published_date=published, provider="fake")


class FakeSearch:
    """`responder(query) -> list[SearchResult]`; records every query."""

    name = "fake"

    def __init__(self, responder=lambda query: []):
        self.responder = responder
        self.queries: list[str] = []
        self.filters: list[tuple[list[str] | None, list[str] | None]] = []  # (include, exclude) per call

    def search(self, query, max_results=5, include_domains=None, exclude_domains=None):
        self.queries.append(query)
        self.filters.append((include_domains, exclude_domains))
        return self.responder(query)


TEST_TIERS = SourceTierConfig(
    tier_1=[TierEntry(publisher="Press One", domains=["press-one.invalid"])],
    tier_2=[
        TierEntry(publisher="Press Two", domains=["press-two.invalid"]),
        TierEntry(publisher="Press Three", domains=["press-three.invalid", "press-three-intl.invalid"]),
    ],
    blocked=BlockRules(domains=["social.invalid"], host_prefixes=["forums."], path_markers=["/forum/"]),
)


@pytest.fixture
def fixture_resolver():
    return EntityResolver(load_seed_file(FIXTURE))


@pytest.fixture(scope="module")
def seed_resolver():
    return EntityResolver()


def deps(resolver, search=None, llm=None, unavailable=None) -> WorkflowDeps:
    return WorkflowDeps(
        llm=llm or FakeLLM(),
        search=search,
        resolver=resolver,
        classifier=SourceClassifier(TEST_TIERS, brands=resolver.seed.brands),
        search_unavailable=unavailable,
    )


def parsed(raw, resolver):
    outcome = parse_query(raw, as_of=AS_OF, llm=FakeLLM(), resolver=resolver)
    assert outcome.query is not None, outcome.errors
    return outcome.query


def plan_for(raw, resolver):
    query = parsed(raw, resolver)
    return plan_research(query, resolve_targets(query, resolver), resolver)


# ------------------------------------------------------------ source tiers (D8)


@pytest.fixture(scope="module")
def classifier(seed_resolver):
    return SourceClassifier(brands=seed_resolver.seed.brands)


@pytest.mark.parametrize(
    ("url", "tier", "publisher", "source_type"),
    [
        ("https://www.vogue.com/fashion-shows/some-show", 1, "Vogue", "press"),
        ("https://vogue.co.uk/article", 1, "Vogue", "press"),
        ("https://wwd.com/fashion-news/x", 1, "WWD", "press"),
        ("https://www.metmuseum.org/art/collection", 1, "The Metropolitan Museum of Art", "museum"),
        ("https://www.dior.com/en_int/fashion", 1, "Dior", "official"),
        ("https://www.loewe.com/eur/en/stories", 1, "Loewe", "official"),
        ("https://www.dazeddigital.com/fashion/article/1", 2, "Dazed", "press"),
        ("https://www.thecut.com/article/x.html", 2, "The Cut", "press"),
        ("https://www.ft.com/content/abc", 2, "Financial Times", "press"),
        ("https://fashionnetwork.com/news/x", 2, "FashionNetwork", "press"),
        ("https://en.wikipedia.org/wiki/Fashion", 3, "en.wikipedia.org", "web"),
        ("https://some-blog.example/post", 3, "some-blog.example", "web"),
        ("https://notvogue.com/post", 3, "notvogue.com", "web"),  # suffix match only on a dot boundary
    ],
)
def test_classify_tiers(classifier, url, tier, publisher, source_type):
    found = classifier.classify(url)
    assert (found.tier, found.publisher, found.source_type) == (tier, publisher, source_type)
    assert found.blocked_reason is None


@pytest.mark.parametrize(
    "url",
    [
        "https://www.reddit.com/r/fashion/comments/x",
        "https://www.instagram.com/p/abc",
        "https://www.tiktok.com/@x/video/1",
        "https://x.com/someone/status/1",
        "https://forums.example.org/thread/1",
        "https://example.org/forum/thread-1",
        "https://www.purseforum.com/threads/x.1",
    ],
)
def test_forums_and_social_media_are_blocked(classifier, url):
    found = classifier.classify(url)
    assert found.tier is None
    assert found.blocked_reason and "blocked" in found.blocked_reason


def test_tier_config_has_no_overlaps():
    config = load_tier_config()
    domains = [d for entry in [*config.tier_1, *config.tier_2] for d in entry.domains]
    assert len(domains) == len(set(domains))
    assert not set(domains) & set(config.blocked.domains)
    publishers = [entry.publisher for entry in [*config.tier_1, *config.tier_2]]
    assert len(publishers) == len(set(publishers))


def test_url_key_dedupes_variants():
    assert url_key("https://www.vogue.com/a/b/") == url_key("http://vogue.com/a/b?utm=1#top")
    assert url_key("https://vogue.com/a") != url_key("https://vogue.com/b")


def test_source_utils_have_no_house_names():
    from src.utils import source_utils

    text = Path(source_utils.__file__).read_text(encoding="utf-8").casefold()
    for name in ("dior", "loewe", "galliano", "anderson"):
        assert name not in text


# ---------------------------------------------------------------- Tavily (D2)


def tavily(handler, key="tvly-test") -> TavilySearchProvider:
    return TavilySearchProvider(api_key=key, client=httpx2.Client(transport=httpx2.MockTransport(handler)))


def test_tavily_request_and_parsing():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx2.Response(200, json={"results": [
            {"title": "A", "url": "https://press-one.invalid/a", "content": "text", "score": 0.9,
             "published_date": "2007-03-01T00:00:00Z"},
            {"title": "no url", "url": ""},
            {"title": None, "url": "https://press-two.invalid/b", "content": None},
        ]})

    results = tavily(handler).search("Maison Test Fall 2010", max_results=3)
    assert seen["url"] == TAVILY_URL
    assert seen["auth"] == "Bearer tvly-test"
    assert seen["body"] == {"query": "Maison Test Fall 2010", "max_results": 3, "search_depth": "basic"}
    assert [r.url for r in results] == ["https://press-one.invalid/a", "https://press-two.invalid/b"]
    assert results[0].published_date == date(2007, 3, 1)
    assert results[0].provider == "tavily"
    assert results[1].title == "https://press-two.invalid/b" and results[1].content == ""


@pytest.mark.parametrize(
    "response",
    [httpx2.Response(401, json={"detail": "bad key"}), httpx2.Response(200, content=b"not json")],
)
def test_tavily_errors_become_search_errors(response):
    with pytest.raises(SearchError):
        tavily(lambda request: response).search("q")


def test_tavily_network_error_becomes_search_error():
    def handler(request):
        raise httpx2.ConnectError("offline", request=request)

    with pytest.raises(SearchError):
        tavily(handler).search("q")


def test_make_search_provider_needs_key(monkeypatch):
    with pytest.raises(ConfigError, match="TAVILY_API_KEY"):
        make_search_provider()
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-x")
    assert isinstance(make_search_provider(), TavilySearchProvider)
    monkeypatch.setenv("SEARCH_PROVIDER", "unknown")
    with pytest.raises(ConfigError, match="not supported"):
        make_search_provider()


# ----------------------------------------------------------------- cache (D10)


def test_cache_mode_from_env(monkeypatch):
    assert cache_mode() == "read_write"
    monkeypatch.setenv("CACHE_MODE", "read_only")
    assert cache_mode() == "read_only"
    monkeypatch.setenv("CACHE_MODE", "sometimes")
    with pytest.raises(ConfigError):
        cache_mode()


def test_search_cache_read_write_then_read_only(tmp_path):
    path = tmp_path / "cache.sqlite"
    inner = FakeSearch(lambda q: [result("https://press-one.invalid/a", content=q)])
    cached = CachedSearchProvider(inner, Cache(path, "read_write"), "fake")
    first = cached.search("q1")
    again = cached.search("q1")
    assert first == again and inner.queries == ["q1"]

    # Demo mode: no provider at all, served from the warmed cache.
    demo = CachedSearchProvider(None, Cache(path, "read_only"), "fake")
    assert demo.search("q1") == first
    with pytest.raises(SearchError, match="not in cache"):
        demo.search("never searched")


def test_search_cache_read_only_never_calls_live(tmp_path):
    inner = FakeSearch()
    cached = CachedSearchProvider(inner, Cache(tmp_path / "c.sqlite", "read_only"), "fake")
    with pytest.raises(SearchError):
        cached.search("q")
    assert inner.queries == []


def test_search_cache_off_always_live_and_stores_nothing(tmp_path):
    path = tmp_path / "c.sqlite"
    inner = FakeSearch()
    cached = CachedSearchProvider(inner, Cache(path, "off"), "fake")
    cached.search("q")
    cached.search("q")
    assert inner.queries == ["q", "q"]
    assert not path.exists()


def test_cache_key_includes_max_results(tmp_path):
    inner = FakeSearch()
    cached = CachedSearchProvider(inner, Cache(tmp_path / "c.sqlite"), "fake")
    cached.search("q", 3)
    cached.search("q", 5)
    assert inner.queries == ["q", "q"]


def test_llm_cache(tmp_path):
    path = tmp_path / "c.sqlite"
    llm = FakeLLM()
    cached = CachedStructuredLLM(llm, Cache(path))
    kwargs = {"model": "m", "instructions": "i", "user_input": "Dior Fall 2027", "schema": QueryExtraction, "temperature": 0.0}
    first = cached.parse(**kwargs)
    assert cached.parse(**kwargs) == first and len(llm.calls) == 1
    assert cached.parse(**{**kwargs, "model": "other"}) == first and len(llm.calls) == 2

    demo = CachedStructuredLLM(FakeLLM(error=AssertionError("must not be called")), Cache(path, "read_only"))
    assert demo.parse(**kwargs) == first
    with pytest.raises(LLMError, match="not in cache"):
        demo.parse(**{**kwargs, "user_input": "Who is John Galliano?"})


# ----------------------------------------------------------- planner (D7)


def test_plan_collection_dior_fw2007(seed_resolver):
    plan = plan_for("Dior Fall/Winter 2007", seed_resolver)
    assert len(plan.tasks) == 1
    task = plan.tasks[0]
    assert task.kind == "collection" and task.task_id == "T1"
    assert "Dior Fall 2007 Ready-to-Wear review" in task.query_rounds[0]
    assert "John Galliano Dior Fall/Winter 2007 collection" in task.query_rounds[0]
    assert len(task.query_rounds) == 3
    assert "Dior" in task.required_terms[0] and task.required_terms[1] == ["2007"]
    assert "John Galliano" in task.description


def test_plan_ambiguous_season_searches_both_candidates(seed_resolver):
    first_round = " | ".join(plan_for("Dior Fall 2027", seed_resolver).tasks[0].query_rounds[0])
    assert "Dior Pre-Fall 2027" in first_round
    assert "Dior Fall 2027" in first_round


def test_plan_person_uses_seed_career(seed_resolver):
    task = plan_for("Who is John Galliano?", seed_resolver).tasks[0]
    assert task.kind == "person"
    # The work first: inspirations, signature work and collections, per career house from the seed.
    assert task.query_rounds[0][:3] == [
        "John Galliano inspirations references art craft", "John Galliano signature designs aesthetic",
        "John Galliano most iconic collections"]
    assert "John Galliano Dior collections designs" in task.query_rounds[0]
    assert "John Galliano fashion designer biography" in task.query_rounds[1]  # biography only on retry
    assert task.press_queries == ["John Galliano Dior runway collection review"]
    assert task.required_terms == [["John Galliano"]]


def test_plan_upcoming_season_searches_announcement(seed_resolver):
    # D1: Pre-Fall 2027 is shown on 4 Dec 2026, after as_of_date (30 Nov 2026).
    upcoming = plan_for("Dior Pre-Fall 2027", seed_resolver).tasks[0].query_rounds[0]
    assert "Dior Pre-Fall 2027 show announcement date location" in upcoming
    past = plan_for("Dior Fall/Winter 2007", seed_resolver).tasks[0].query_rounds[0]
    assert not any("announcement" in query for query in past)


def test_plan_brand_period_searches_each_tenure(seed_resolver):
    task = plan_for("What was Dior like in the 1990s?", seed_resolver).tasks[0]
    assert task.kind == "brand_period"
    first_round = " | ".join(task.query_rounds[0])
    assert "Dior 1990s collections signature looks" in first_round
    assert "Ferré" in first_round and "Galliano" in first_round


def test_plan_comparison_one_task_per_side(seed_resolver):
    plan = plan_for("Galliano Dior vs Anderson Dior", seed_resolver)
    assert [t.kind for t in plan.tasks] == ["brand_director_era", "brand_director_era"]
    assert [t.target_index for t in plan.tasks] == [0, 1]
    assert any("Jonathan Anderson" in group for group in plan.tasks[1].required_terms)


def test_plan_general_topic_uses_season_context(seed_resolver):
    plan = plan_for("Luxury fashion trends this season", seed_resolver)
    assert [t.kind for t in plan.tasks] == ["general_topic"]
    assert plan.tasks[0].target_index is None
    assert "Luxury fashion trends Spring 2027" in plan.tasks[0].query_rounds[0]
    assert plan.tasks[0].required_terms == []


def test_plan_is_deterministic(seed_resolver):
    assert plan_for("Dior Fall/Winter 2007", seed_resolver) == plan_for("Dior Fall/Winter 2007", seed_resolver)


def test_planner_has_no_house_names():
    text = Path(research_planner.__file__).read_text(encoding="utf-8").casefold()
    for name in ("dior", "loewe", "galliano", "anderson"):
        assert name not in text


# --------------------------------------------------------- validator (D8)


def single_task_plan(required=(("Maison Test",), ("2010",))) -> ResearchPlan:
    return ResearchPlan(tasks=[
        SearchTask(task_id="T1", target_index=0, kind="collection", description="x",
                   query_rounds=[["q"]], required_terms=[list(g) for g in required]),
        SearchTask(task_id="T2", target_index=0, kind="collection", description="y",
                   query_rounds=[["q2"]], required_terms=[list(g) for g in required]),
    ])


def retrieved(task_id, *results):
    return [RetrievedResult(task_id=task_id, query="q", round=0, result=r) for r in results]


def classify_fixture(fixture_resolver):
    return SourceClassifier(TEST_TIERS, brands=fixture_resolver.seed.brands)


RELEVANT = "Maison Test Fall 2010 show fixture text"


def test_validator_blocks_filters_dedupes_and_ranks(fixture_resolver):
    items = [
        *retrieved("T1",
            result("https://blog.invalid/post", content=RELEVANT, score=0.99),
            result("https://press-two.invalid/review/", content=RELEVANT, score=0.2),
            result("https://social.invalid/p/1", content=RELEVANT),
            result("https://forums.press-two.invalid/t/1", content=RELEVANT),
            result("https://press-one.invalid/other", content="Another house entirely, 2010"),
            result("https://www.press-one.invalid/review?ref=x", content=RELEVANT, score=0.1),
        ),
        *retrieved("T2", result("http://press-two.invalid/review", content=RELEVANT)),
    ]
    at = datetime(2026, 11, 30, tzinfo=UTC)
    outcome = validate_evidence(single_task_plan(), items, classify_fixture(fixture_resolver), retrieved_at=at)

    assert [e.source.url for e in outcome.evidence] == [
        "https://www.press-one.invalid/review?ref=x",  # tier 1 first despite a low score
        "https://press-two.invalid/review/",
        "https://blog.invalid/post",
    ]
    assert [e.source.source_id for e in outcome.evidence] == ["S1", "S2", "S3"]
    assert [e.source.tier for e in outcome.evidence] == [1, 2, 3]
    assert outcome.evidence[1].task_ids == ["T1", "T2"]  # same page found by two tasks
    assert outcome.evidence[0].source.retrieved_at == at
    reasons = " | ".join(r.reason for r in outcome.rejected)
    assert "forum/social media" in reasons and "forum section" in reasons
    assert "no mention of Maison Test" in reasons

    coverage = {c.task_id: c for c in outcome.coverage}
    assert coverage["T1"].sufficient and coverage["T1"].strong_publishers == ["Press One", "Press Two"]
    assert not coverage["T2"].sufficient and "only one" in coverage["T2"].note


def test_same_publisher_on_two_domains_is_not_independent(fixture_resolver):
    items = retrieved("T1",
        result("https://press-three.invalid/a", content=RELEVANT),
        result("https://press-three-intl.invalid/a", content=RELEVANT),
    )
    coverage = validate_evidence(single_task_plan(), items, classify_fixture(fixture_resolver)).coverage[0]
    assert not coverage.sufficient and coverage.strong_publishers == ["Press Three"]


def test_official_site_counts_as_tier_1(fixture_resolver):
    items = retrieved("T1",
        result("https://www.maison-test.invalid/fall-2010", content=RELEVANT),
        result("https://press-two.invalid/a", content=RELEVANT),
    )
    outcome = validate_evidence(single_task_plan(), items, classify_fixture(fixture_resolver))
    assert outcome.evidence[0].source.source_type == "official"
    assert outcome.evidence[0].source.publisher == "Maison Test"
    assert outcome.coverage[0].sufficient


def test_tier_3_only_and_empty_coverage_notes(fixture_resolver):
    outcome = validate_evidence(
        single_task_plan(), retrieved("T1", result("https://blog.invalid/a", content=RELEVANT)),
        classify_fixture(fixture_resolver),
    )
    notes = {c.task_id: c.note for c in outcome.coverage}
    assert "unverified" in notes["T1"]
    assert notes["T2"] == "no relevant sources found"


def test_relevance_is_accent_insensitive_and_word_bounded(fixture_resolver):
    plan = single_task_plan(required=(("Gianfranco Ferré",),))
    items = retrieved("T1",
        result("https://press-one.invalid/a", content="GIANFRANCO FERRE at work"),
        result("https://press-two.invalid/a", content="Gianfranco Ferréx is not him"),
    )
    outcome = validate_evidence(plan, items, classify_fixture(fixture_resolver))
    assert [e.source.publisher for e in outcome.evidence] == ["Press One"]


def test_validator_has_no_house_names():
    text = Path(validator.__file__).read_text(encoding="utf-8").casefold()
    for name in ("dior", "loewe", "galliano", "anderson"):
        assert name not in text


# ------------------------------------------------------------- researcher


def test_run_searches_records_failures_and_continues():
    def responder(query):
        if query == "bad":
            raise SearchError("quota")
        return [result("https://press-one.invalid/" + query)]

    plan = ResearchPlan(tasks=[SearchTask(task_id="T1", target_index=0, kind="brand", description="x",
                                          query_rounds=[["bad", "good"], ["later"]])])
    results, errors = researcher.run_searches(plan, FakeSearch(responder), round_index=0)
    assert [r.query for r in results] == ["good"]
    assert errors == ["web_research: T1 'bad': quota"]
    results, _ = researcher.run_searches(plan, FakeSearch(responder), round_index=1, task_ids=["T2"])
    assert results == []


# ------------------------------------------------------------------ graph (D7)


def fixture_responder(by_round):
    """Answer by query wording: round-0 queries contain 'review'/'collection',
    retry 1 contains 'runway show', retry 2 'fashion show'."""

    def respond(query):
        if "review" in query or query.endswith("collection"):
            return by_round.get(0, [])
        if "runway show" in query:
            return by_round.get(1, [])
        if "fashion show" in query:
            return by_round.get(2, [])
        return []

    return respond


def run(raw, resolver, search, **kwargs):
    return run_research(raw, as_of=AS_OF, deps=deps(resolver, search=search, **kwargs))


def test_graph_resolves_plans_and_validates(fixture_resolver):
    search = FakeSearch(fixture_responder({0: [
        result("https://press-one.invalid/mt-fall-2010", content=RELEVANT),
        result("https://press-two.invalid/mt-fall-2010", content=RELEVANT),
        result("https://social.invalid/mt", content=RELEVANT),
    ]}))
    state = run("Maison Test FW2010", fixture_resolver, search)

    assert state.errors == []
    target_ = state.query.targets[0]
    assert target_.resolved_director_ids == ["founder"] and target_.resolution_outcome == "resolved"
    assert len(state.resolutions) == 1 and state.resolutions[0].outcome == "resolved"
    assert [t.task_id for t in state.plan.tasks] == ["T1"]
    assert state.research_round == 1  # sufficient on the first round: no retry
    task = state.plan.tasks[0]
    # First round = planned queries + the official-site search (D8 v5).
    assert search.queries == [*task.query_rounds[0], *(site.query for site in task.site_searches)]
    assert search.filters[-1][0] == ["maison-test.invalid"]
    assert [e.source.publisher for e in state.evidence] == ["Press One", "Press Two"]
    assert state.coverage[0].sufficient
    assert len(state.rejected) == 1


def test_graph_retries_only_insufficient_tasks(fixture_resolver):
    search = FakeSearch(fixture_responder({
        0: [result("https://press-one.invalid/mt-fall-2010-a", content=RELEVANT)],
        1: [result("https://press-two.invalid/mt-fall-2010-b", content=RELEVANT)],
    }))
    state = run("Maison Test FW2010", fixture_resolver, search)
    assert state.research_round == 2
    assert state.coverage[0].sufficient
    assert {r.round for r in state.search_results} == {0, 1}


def test_graph_stops_after_two_retries(fixture_resolver):
    search = FakeSearch(fixture_responder({0: [result("https://blog.invalid/mt-fall-2010", content=RELEVANT)]}))
    state = run("Maison Test FW2010", fixture_resolver, search)
    assert state.research_round == 3  # first search + 2 retries (D7)
    assert not state.coverage[0].sufficient
    assert "unverified" in state.coverage[0].note
    assert state.errors == []


def test_graph_without_search_provider_degrades(fixture_resolver):
    state = run("Maison Test FW2010", fixture_resolver, None, unavailable="TAVILY_API_KEY is not set")
    assert state.query.targets[0].resolved_director_ids == ["founder"]
    assert state.plan.tasks
    assert state.research_round == 1  # no pointless retries
    assert state.errors == ["web_research: search unavailable: TAVILY_API_KEY is not set"]
    assert not state.coverage[0].sufficient


def test_graph_stops_cleanly_when_parser_fails(fixture_resolver):
    state = run("Maison Test FW2010", fixture_resolver, FakeSearch(), llm=FakeLLM(error=LLMError("refused")))
    assert state.query is None and state.plan is None
    assert len(state.errors) == 1 and state.errors[0].startswith("query_parser: LLM extraction failed")


def test_graph_node_crash_is_caught(fixture_resolver, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("planner bug")

    monkeypatch.setattr(workflow, "plan_research", boom)
    state = run("Maison Test FW2010", fixture_resolver, FakeSearch())
    assert state.plan is None
    assert state.errors == ["research_planner: unexpected error: RuntimeError: planner bug"]


def test_graph_era_query(fixture_resolver):
    def respond(query):
        return [result(f"https://press-one.invalid/{len(query)}", content="Founder Designer at Maison Test")]

    state = run("Founder Designer at Maison Test", fixture_resolver, FakeSearch(respond))
    task = state.plan.tasks[0]
    assert task.kind == "brand_director_era"
    assert "Founder Designer at Maison Test" in task.query_rounds[0]
    assert state.evidence and state.errors == []


def test_graph_dior_fw2007_end_to_end(seed_resolver):
    # D13 #1 through the M4 graph. Results are fixtures on .invalid domains.
    page = "Dior Fall 2007 ready-to-wear fixture text"
    search = FakeSearch(lambda q: [result("https://press-one.invalid/fall-2007-ready-to-wear/1", content=page),
                                   result("https://press-two.invalid/fall-2007-ready-to-wear/1", content=page)])
    state = run("Dior Fall/Winter 2007", seed_resolver, search)
    assert state.query.targets[0].resolved_director_ids == ["john-galliano"]
    assert state.coverage[0].sufficient and state.research_round == 1


def test_build_graph_nodes():
    graph = build_graph(deps(EntityResolver(load_seed_file(FIXTURE))))
    assert {"query_parser", "entity_resolver", "research_planner", "web_research", "evidence_validator"} <= set(
        graph.get_graph().nodes
    )


def test_default_deps_without_search_key(monkeypatch):
    deps_ = default_deps()
    assert deps_.search is None and "TAVILY_API_KEY" in deps_.search_unavailable
    monkeypatch.setenv("CACHE_MODE", "read_only")
    deps_ = default_deps()
    assert isinstance(deps_.search, CachedSearchProvider) and deps_.search.inner is None


def test_default_deps_rejects_bad_cache_mode(monkeypatch):
    monkeypatch.setenv("CACHE_MODE", "nope")
    with pytest.raises(ConfigError):
        default_deps()


# --------------------------------------------------------------------- CLI


def test_cli_renders_target_sources_and_coverage(fixture_resolver, monkeypatch, capsys):
    search = FakeSearch(fixture_responder({0: [
        result("https://press-one.invalid/a", title="Fall 2010 review", content=RELEVANT),
        result("https://press-two.invalid/mt-fall-2010", content=RELEVANT),
        result("https://social.invalid/c", content=RELEVANT),
    ]}))
    state = run("Maison Test FW2010", fixture_resolver, search)
    monkeypatch.setattr(cli, "run_research", lambda raw, as_of=None: state)

    assert cli.main(["Maison Test FW2010", "--trace", "--show-rejected"]) == 0
    out = capsys.readouterr().out
    assert "Intent: collection" in out
    assert "Target 1: Maison Test · FW 2010" in out
    assert "[resolved]" in out
    assert "T1  Maison Test FW 2010" in out
    assert "[S1] tier 1 · Press One" in out
    assert "T1  OK" in out
    assert "Rejected" in out and "social.invalid" in out


def test_cli_json_and_failure_exit_codes(fixture_resolver, monkeypatch, capsys):
    failed = run("Maison Test FW2010", fixture_resolver, None, llm=FakeLLM(error=LLMError("down")))
    monkeypatch.setattr(cli, "run_research", lambda raw, as_of=None: failed)
    assert cli.main(["Maison Test FW2010", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["errors"]

    def config_error(raw, as_of=None):
        raise ConfigError("CACHE_MODE must be one of ...")

    monkeypatch.setattr(cli, "run_research", config_error)
    assert cli.main(["x"]) == 2
