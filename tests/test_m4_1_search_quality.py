"""M4.1: search-quality fixes found in the first live run.

Regression tests replay the raw Tavily responses captured live in M4
(tests/fixtures/live_search/m4/) through the Tavily adapter (MockTransport),
the planner and the validator. No network. Synthetic pages use `.invalid` domains.
"""

import json
from datetime import date
from pathlib import Path

import httpx2
import pytest

from src.agents.query_parser import resolve_targets
from src.agents.research_planner import plan_research
from src.agents.validator import validate_evidence
from src.graph.workflow import WorkflowDeps, run_research
from src.models.query import (
    Line,
    ResearchIntent,
    ResearchQuery,
    ResearchTarget,
    SeasonType,
)
from src.models.research import ResearchPlan, RetrievedResult, SearchTask
from src.resolvers.entity_resolver import EntityResolver
from src.tools.cache import Cache, CachedSearchProvider
from src.tools.web_search import SearchResult, TavilySearchProvider
from src.utils.seasons import find_season_mentions, mentions_period
from src.utils.source_utils import (
    SourceClassifier,
    SourceTierConfig,
    load_tier_config,
    registrable_label,
)

LIVE = Path(__file__).parent / "fixtures" / "live_search" / "m4"
AS_OF = date(2026, 12, 2)


@pytest.fixture(scope="module")
def resolver():
    return EntityResolver()


@pytest.fixture(scope="module")
def classifier(resolver):
    return SourceClassifier(brands=resolver.seed.brands)


def query(intent, **target) -> ResearchQuery:
    return ResearchQuery(raw_query="x", intent=intent, targets=[ResearchTarget(**target)], as_of_date=AS_OF)


def plan(resolver, research_query) -> ResearchPlan:
    return plan_research(research_query, resolve_targets(research_query, resolver), resolver)


# ------------------------------------------------- live fixture regressions


def replay(name: str, resolver, classifier):
    """Run a captured live search through adapter + planner + validator, offline."""
    data = json.loads((LIVE / name).read_text(encoding="utf-8"))
    research_query = ResearchQuery.model_validate(data["parsed_query"])
    research_plan = plan(resolver, research_query)
    assert [task.task_id for task in research_plan.tasks] == ["T1"]
    items: list[RetrievedResult] = []
    for call in data["calls"]:
        body = call["response"]
        client = httpx2.Client(transport=httpx2.MockTransport(lambda request, body=body: httpx2.Response(200, json=body)))
        found = TavilySearchProvider(api_key="tvly-test", client=client).search(call["request"]["query"])
        items += [RetrievedResult(task_id="T1", query=call["request"]["query"], round=call["round"], result=r)
                  for r in found]
    return validate_evidence(research_plan, items, classifier)


def rejection(outcome, url_part: str) -> str:
    reasons = [r.reason for r in outcome.rejected if url_part in r.url]
    assert reasons, f"{url_part} was not rejected"
    return reasons[0]


def status(outcome, url_part: str) -> str:
    items = [e for e in outcome.evidence if url_part in e.source.url]
    assert items, f"{url_part} was not kept"
    return items[0].status_by_task["T1"]


def test_live_fw2007_other_seasons_and_pinterest_ca_rejected(resolver, classifier):
    outcome = replay("dior_fw2007.json", resolver, classifier)
    assert rejection(outcome, "vogue.com/fashion-shows/resort-2007/").startswith("wrong season: page names RESORT 2007")
    assert rejection(outcome, "christian-dior-spring-2007-rtw").startswith("wrong season: page names SS 2007")
    for page in ("pinterest.ca/ideas/dior-fall-2007-couture", "pinterest.ca/ideas/dior-fashion-show-2007"):
        assert "blocked source" in rejection(outcome, page)
    assert not any("pinterest" in e.source.url or "youtube" in e.source.url for e in outcome.evidence)
    # M4 reported "single_source: Vogue" from those two wrong-season pages.
    coverage = outcome.coverage[0]
    assert coverage.strong_publishers == [] and not coverage.sufficient


def test_live_fw2016_spring_couture_and_prefall_rejected(resolver, classifier):
    outcome = replay("dior_fw2016.json", resolver, classifier)
    assert "SS 2016" in rejection(outcome, "vogue.com/fashion-shows/spring-2016-ready-to-wear/")
    assert "SS 2016" in rejection(outcome, "dior-spring-2016-ready-to-wear-runway-backstage")
    assert "PRE_FALL 2016" in rejection(outcome, "web.archive.org")
    # SCMP's slug is opaque, but its title says "haute couture autumn/winter 2016".
    assert "COUTURE_FW 2016" in rejection(outcome, "scmp.com")
    assert status(outcome, "elle.com/runway/g27919") == "counted"
    assert status(outcome, "i-d.co/article/the-palace-of-dior") == "season_unconfirmed"
    coverage = outcome.coverage[0]
    assert coverage.strong_publishers == ["ELLE"] and not coverage.sufficient  # M4 said 4 publishers
    assert coverage.context_source_ids and "context only" in coverage.note


def test_live_person_profile_unchanged(resolver, classifier):
    outcome = replay("who_is_john_galliano.json", resolver, classifier)
    assert "blocked source" in rejection(outcome, "instagram.com")
    assert all(e.status_by_task["T1"] == "counted" for e in outcome.evidence)  # no season/period check
    assert outcome.coverage[0].strong_publishers == ["The Business of Fashion", "South China Morning Post", "FashionUnited"]


def test_live_1990s_period_and_official_museum_site(resolver, classifier):
    outcome = replay("dior_in_the_1990s.json", resolver, classifier)
    assert "blocked source" in rejection(outcome, "pinterest.ca/ideas/christian-dior-90s")
    galerie = next(e for e in outcome.evidence if "galeriedior.com" in e.source.url)
    assert (galerie.source.tier, galerie.source.source_type, galerie.source.publisher) == (1, "official", "Dior")
    assert outcome.coverage[0].sufficient


# ------------------------------------------------------ line-aware aliases


def test_menswear_label_page_rejected_for_womenswear_task(resolver, classifier):
    task_plan = plan(resolver, query(ResearchIntent.COLLECTION, brand="Dior", season_type=SeasonType.FW, season_year=2007))
    task = task_plan.tasks[0]
    assert task.line == Line.WOMENSWEAR_RTW
    assert "Dior Homme" not in task.required_terms[0] and "Christian Dior" in task.required_terms[0]
    assert task.excluded_terms == {"Dior Homme": "menswear", "Dior Men": "menswear"}

    page = SearchResult(title="Dior Homme Fall 2007", url="https://menswear-press.invalid/shows/dior-homme-fall-2007",
                        content="Dior Homme fall 2007 menswear show")
    outcome = validate_evidence(task_plan, [RetrievedResult(task_id="T1", query="q", round=0, result=page)], classifier)
    assert outcome.evidence == []
    assert outcome.rejected[0].reason.startswith("other line: page is about Dior Homme (menswear)")


def test_menswear_label_page_counts_for_menswear_task(resolver, classifier):
    research_query = query(ResearchIntent.COLLECTION, brand="Dior", season_type=SeasonType.FW, season_year=2007,
                           line=Line.MENSWEAR)
    task_plan = plan(resolver, research_query)
    assert "Dior Homme" in task_plan.tasks[0].required_terms[0] and task_plan.tasks[0].excluded_terms == {}
    page = SearchResult(title="Dior Homme Fall 2007", url="https://menswear-press.invalid/shows/dior-homme-fall-2007",
                        content="Dior Homme fall 2007 menswear show")
    outcome = validate_evidence(task_plan, [RetrievedResult(task_id="T1", query="q", round=0, result=page)], classifier)
    assert outcome.evidence[0].status_by_task == {"T1": "counted"}


def test_line_alias_still_identifies_the_brand(resolver):
    assert resolver.find_brand("Dior Homme").brand_id == "dior"
    assert resolver.find_brand("Dior Men").brand_id == "dior"


# ---------------------------------------------------------- season check


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/fashion-shows/resort-2007/christian-dior", [("RESORT", 2007, "pre_collection")]),
        ("/fashion-shows/spring-2016-ready-to-wear/x", [("SS", 2016, "womenswear_rtw")]),
        ("Christian Dior Fall 2016 Ready-to-Wear Show", [("FW", 2016, "womenswear_rtw")]),
        ("/fashion-shows/pre-fall-2016/x", [("PRE_FALL", 2016, "pre_collection")]),
        ("haute couture autumn/winter 2016", [("COUTURE_FW", 2016, "couture")]),
        ("Fall 2007 Couture", [("COUTURE_FW", 2007, "couture")]),
        ("/fashion-shows/fall-2007-menswear/x", [("FW", 2007, "menswear")]),
        ("Fall/Winter 2016/17", [("FW", 2016, None)]),
        # Live M4.1 run: a range's end year must not hide the qualifier after it.
        ("Dior Fall-winter 2007-2008 - Couture", [("COUTURE_FW", 2007, "couture"), ("COUTURE_SS/COUTURE_FW", 2008, "couture")]),
        ("FW07 and S/S 2008", [("FW", 2007, None), ("SS", 2008, None)]),
        ("the rise and fall of a designer, 2007", []),  # a season word must sit next to the year
        ("the palace of dior", []),
    ],
)
def test_find_season_mentions(text, expected):
    found = [("/".join(c.value for c in m.candidates), m.year, m.line.value if m.line else None)
             for m in find_season_mentions(text, reference_year=2007)]
    assert found == expected


def season_task(seasons, year, line) -> ResearchPlan:
    return ResearchPlan(tasks=[SearchTask(
        task_id="T1", target_index=0, kind="collection", description="x", query_rounds=[["q"]],
        required_terms=[["Maison Test"]], seasons=seasons, season_year=year, line=line,
    )])


@pytest.mark.parametrize(
    ("url", "title", "outcome"),
    [
        ("https://p.invalid/fall-2010-ready-to-wear/maison-test", "", "counted"),
        ("https://p.invalid/a", "Maison Test Fall/Winter 2010", "counted"),
        ("https://p.invalid/a", "Maison Test review", "season_unconfirmed"),
        ("https://p.invalid/spring-2010-ready-to-wear/maison-test", "", "rejected"),
        ("https://p.invalid/fall-2011-ready-to-wear/maison-test", "", "rejected"),  # other year
        ("https://p.invalid/fall-2010-couture/maison-test", "", "rejected"),  # couture is not FW RTW
        ("https://p.invalid/fall-2010-menswear/maison-test", "", "rejected"),  # other line
    ],
)
def test_season_check_for_fw_rtw_task(classifier, url, title, outcome):
    page = SearchResult(title=title, url=url, content="Maison Test show")
    result = validate_evidence(season_task([SeasonType.FW], 2010, Line.WOMENSWEAR_RTW),
                               [RetrievedResult(task_id="T1", query="q", round=0, result=page)], classifier)
    if outcome == "rejected":
        assert result.evidence == [] and result.rejected[0].reason.startswith(("wrong season", "other line"))
    else:
        assert result.evidence[0].status_by_task == {"T1": outcome}


def test_bare_couture_is_unconfirmed_for_a_couture_task(classifier):
    page = SearchResult(title="Maison Test Couture 2010", url="https://p.invalid/a", content="Maison Test")
    result = validate_evidence(season_task([SeasonType.COUTURE_FW], 2010, Line.COUTURE),
                               [RetrievedResult(task_id="T1", query="q", round=0, result=page)], classifier)
    assert result.evidence[0].status_by_task == {"T1": "season_unconfirmed"}


def test_unconfirmed_pages_do_not_count_toward_coverage(classifier):
    config = SourceTierConfig.model_validate({"tier_1": [{"publisher": "P1", "domains": ["p1.invalid"]}],
                                              "tier_2": [{"publisher": "P2", "domains": ["p2.invalid"]}]})
    pages = [SearchResult(title="Maison Test Fall 2010 review", url="https://p1.invalid/a", content="Maison Test"),
             SearchResult(title="Maison Test review", url="https://p2.invalid/a", content="Maison Test")]
    result = validate_evidence(season_task([SeasonType.FW], 2010, Line.WOMENSWEAR_RTW),
                               [RetrievedResult(task_id="T1", query="q", round=0, result=p) for p in pages],
                               SourceClassifier(config))
    coverage = result.coverage[0]
    assert not coverage.sufficient and coverage.strong_publishers == ["P1"]
    assert coverage.source_ids == ["S1"] and coverage.context_source_ids == ["S2"]


# ----------------------------------------------------------- period check


@pytest.mark.parametrize(
    ("text", "inside"),
    [
        ("Dior in the 1990s", True),
        ("the '90s at the house", True),
        ("Ferré, 1989-1996", True),
        ("founded in 1946", False),
        ("the 2000s", False),
        ("no dates here", False),
    ],
)
def test_mentions_period(text, inside):
    assert mentions_period(text, 1990, 1999) is inside


def test_period_task_marks_pages_without_the_period_as_background(resolver, classifier):
    task_plan = plan(resolver, query(ResearchIntent.BRAND_PERIOD, brand="Dior", year_from=1990, year_to=1999))
    assert (task_plan.tasks[0].year_from, task_plan.tasks[0].year_to) == (1990, 1999)
    pages = [SearchResult(title="Dior history", url="https://a.invalid/history", content="Dior was founded in 1946."),
             SearchResult(title="Dior in the '90s", url="https://b.invalid/90s", content="Dior")]
    outcome = validate_evidence(task_plan, [RetrievedResult(task_id="T1", query="q", round=0, result=p) for p in pages],
                                classifier)
    statuses = {e.source.url: e.status_by_task["T1"] for e in outcome.evidence}
    assert statuses == {"https://b.invalid/90s": "counted", "https://a.invalid/history": "background"}
    assert "background" in outcome.coverage[0].note


# -------------------------------------------------------- blocklist pattern


@pytest.mark.parametrize(
    ("host", "label"),
    [("pinterest.ca", "pinterest"), ("uk.pinterest.com", "pinterest"), ("pinterest.co.uk", "pinterest"),
     ("www.pinterest.com.au", "pinterest"), ("youtu.be", "youtu"), ("x.com", "x"), ("vogue.co.uk", "vogue")],
)
def test_registrable_label(host, label):
    assert registrable_label(host) == label


@pytest.mark.parametrize(
    "url",
    ["https://www.pinterest.ca/ideas/x", "https://uk.pinterest.com/pin/1", "https://pinterest.co.uk/pin/1",
     "https://www.pinterest.de/pin/1", "https://m.youtube.com/watch?v=1", "https://www.youtube.co.uk/watch",
     "https://www.reddit.co/r/x", "https://instagram.fr/p/1"],
)
def test_blocked_platforms_on_any_country_domain(classifier, url):
    assert "blocked source" in (classifier.classify(url).blocked_reason or "")


@pytest.mark.parametrize("url", ["https://notpinterest.com/a", "https://pinterest-fan.invalid/a",
                                 "https://www.youtubers-blog.invalid/a", "https://xbox.com/a"])
def test_platform_names_inside_other_names_are_not_blocked(classifier, url):
    assert classifier.classify(url).blocked_reason is None


def test_search_exclude_domains_are_all_blocked_and_tiers_never_blocked(classifier):
    config = load_tier_config()
    assert config.blocked.search_exclude_domains
    for domain in config.blocked.search_exclude_domains:
        assert classifier.classify(f"https://{domain}/x").blocked_reason, domain
    for entry in [*config.tier_1, *config.tier_2]:
        for domain in entry.domains:
            assert classifier.classify(f"https://{domain}/x").blocked_reason is None, domain


# ----------------------------------------------------- planner and retries


def test_collection_plan_has_runway_style_query_on_retry(resolver):
    rounds = plan(resolver, query(ResearchIntent.COLLECTION, brand="Dior", season_type=SeasonType.FW,
                                  season_year=2007)).tasks[0].query_rounds
    assert "Christian Dior Fall 2007 Ready-to-Wear" in rounds[1]
    couture = plan(resolver, query(ResearchIntent.COLLECTION, brand="Dior", season_type=SeasonType.COUTURE_SS,
                                   season_year=1999)).tasks[0]
    assert "Christian Dior Spring 1999 Couture" in couture.query_rounds[1]
    assert couture.seasons == [SeasonType.COUTURE_SS] and couture.line == Line.COUTURE


def test_interim_duo_queries_name_both_directors(resolver):
    rounds = plan(resolver, query(ResearchIntent.COLLECTION, brand="Dior", season_type=SeasonType.FW,
                                  season_year=2016)).tasks[0].query_rounds
    assert "Lucie Meier and Serge Ruffieux Dior Fall/Winter 2016 collection" in rounds[0]
    assert any("Serge Ruffieux" in q for q in rounds[2])


def test_strong_domains_include_tiers_and_official_sites(classifier):
    domains = classifier.strong_domains()
    assert {"vogue.com", "wwd.com", "elle.com", "dior.com", "galeriedior.com"} <= set(domains)
    assert not any(classifier.classify(f"https://{d}/").tier == 3 for d in domains)


class RecordingSearch:
    name = "fake"

    def __init__(self):
        self.calls: list[dict] = []

    def search(self, query, max_results=5, include_domains=None, exclude_domains=None):
        self.calls.append({"query": query, "include": include_domains, "exclude": exclude_domains})
        return []  # nothing found: every round runs


class NoLLM:
    def parse(self, **kwargs):
        raise AssertionError("not used")


def test_graph_excludes_blocked_always_and_restricts_retries_to_strong_domains(resolver, classifier, monkeypatch):
    """Round 0: open web + one official-site search; retries: tier-1/2 + official domains only."""
    from src.graph import workflow

    search = RecordingSearch()
    deps = WorkflowDeps(llm=NoLLM(), search=search, resolver=resolver, classifier=classifier)
    hand_query = query(ResearchIntent.COLLECTION, brand="Dior", season_type=SeasonType.FW, season_year=2007)

    def fake_parser(raw, *, as_of, llm, resolver, resolve):
        from src.agents.query_parser import ParseResult

        return ParseResult(query=hand_query, errors=[])

    monkeypatch.setattr(workflow, "parse_query", fake_parser)
    state = run_research("Dior FW2007", as_of=AS_OF, deps=deps)
    assert state.research_round == 3
    task = state.plan.tasks[0]
    site_queries = [site.query for site in task.site_searches]
    first = [c for c in search.calls if c["query"] in task.query_rounds[0]]
    site = [c for c in search.calls if c["query"] in site_queries]
    retries = [c for c in search.calls if c not in first and c not in site]
    assert first and retries
    assert all(c["include"] is None for c in first)
    assert [c["include"] for c in site] == [["dior.com", "galeriedior.com"]]  # once, first round only
    assert all(c["include"] == classifier.strong_domains() for c in retries)
    assert all("pinterest.ca" in c["exclude"] for c in search.calls)


def test_tavily_sends_domain_filters():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx2.Response(200, json={"results": []})

    provider = TavilySearchProvider(api_key="k", client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    provider.search("q", 5, include_domains=["vogue.com"], exclude_domains=["pinterest.com"])
    assert seen["include_domains"] == ["vogue.com"] and seen["exclude_domains"] == ["pinterest.com"]


def test_cache_key_includes_domain_filters(tmp_path):
    inner = RecordingSearch()
    cached = CachedSearchProvider(inner, Cache(tmp_path / "c.sqlite"), "fake")
    cached.search("q", 5)
    cached.search("q", 5, include_domains=["vogue.com"])
    cached.search("q", 5, include_domains=["vogue.com"])
    assert len(inner.calls) == 2


# ------------------------------------------------- official house sites (D8 v5)


def test_every_task_kind_looks_up_the_official_site_first(resolver):
    collection = plan(resolver, query(ResearchIntent.COLLECTION, brand="Dior", season_type=SeasonType.FW,
                                      season_year=2007)).tasks[0]
    assert [(s.query, s.domains) for s in collection.site_searches] == [
        ("Dior Fall 2007 Ready-to-Wear show", ["dior.com", "galeriedior.com"])
    ]
    person = plan(resolver, query(ResearchIntent.PERSON_PROFILE, director="Jonathan Anderson")).tasks[0]
    assert {(s.query, tuple(s.domains)) for s in person.site_searches} == {
        ("Jonathan Anderson Dior", ("dior.com", "galeriedior.com")),
        ("Jonathan Anderson Loewe", ("loewe.com",)),
    }
    period = plan(resolver, query(ResearchIntent.BRAND_PERIOD, brand="Dior", year_from=1990, year_to=1999)).tasks[0]
    assert [s.query for s in period.site_searches] == ["Dior 1990s"]


def test_house_outside_the_seed_has_no_site_search(resolver):
    task = plan(resolver, query(ResearchIntent.BRAND_OVERVIEW, brand="Unknown House")).tasks[0]
    assert task.site_searches == []


def test_site_searches_run_in_first_round_only():
    from src.agents.researcher import run_searches
    from src.models.research import SiteSearch

    task = SearchTask(task_id="T1", target_index=0, kind="brand", description="x", query_rounds=[["a"], ["b"]],
                      site_searches=[SiteSearch(query="house history", domains=["house.invalid"])])
    search = RecordingSearch()
    run_searches(ResearchPlan(tasks=[task]), search, 0, exclude_domains=["pinterest.com"])
    run_searches(ResearchPlan(tasks=[task]), search, 1, include_domains=["press.invalid"])
    assert [(c["query"], c["include"]) for c in search.calls] == [
        ("a", None), ("house history", ["house.invalid"]), ("b", ["press.invalid"])
    ]
    assert search.calls[1]["exclude"] == ["pinterest.com"]


def test_press_queries_run_once_on_the_press():
    """Found live (2026-12-08): open searches brought almost no runway reviews, so few named collections."""
    from src.agents.researcher import run_searches

    task = SearchTask(task_id="T1", target_index=0, kind="person", description="x", query_rounds=[["a"], ["b"]],
                      press_queries=["designer runway collection review"])
    search = RecordingSearch()
    run_searches(ResearchPlan(tasks=[task]), search, 0, press_domains=["press.invalid"])
    run_searches(ResearchPlan(tasks=[task]), search, 1, press_domains=["press.invalid"])
    assert [(c["query"], c["include"]) for c in search.calls] == [
        ("a", None), ("designer runway collection review", ["press.invalid"]), ("b", None)]


def test_press_domains_are_press_only():
    config = SourceTierConfig.model_validate({
        "tier_1": [{"publisher": "P1", "domains": ["p1.invalid"]},
                   {"publisher": "M", "type": "museum", "domains": ["museum.invalid"]}],
        "tier_2": [{"publisher": "P2", "domains": ["p2.invalid"]}]})
    assert SourceClassifier(config, brands=[]).press_domains() == ["p1.invalid", "p2.invalid"]


def official_task_plan() -> ResearchPlan:
    return ResearchPlan(tasks=[SearchTask(task_id="T1", target_index=0, kind="brand", description="x",
                                          query_rounds=[["q"]], required_terms=[["Maison Test"]])])


def coverage_for(urls):
    config = SourceTierConfig.model_validate({"tier_1": [{"publisher": "P1", "domains": ["p1.invalid"]}],
                                              "tier_2": [{"publisher": "P2", "domains": ["p2.invalid"]}]})
    from src.models.collection import Brand

    house = Brand(brand_id="mt", name="Maison Test", official_domains=["maison-test.invalid", "mt-museum.invalid"],
                  source_url="https://fixture.invalid/mt", last_verified=date(2026, 12, 2))
    pages = [SearchResult(title="Maison Test", url=url, content="Maison Test") for url in urls]
    return validate_evidence(official_task_plan(), [RetrievedResult(task_id="T1", query="q", round=0, result=p)
                                                    for p in pages], SourceClassifier(config, brands=[house])).coverage[0]


def test_house_site_alone_is_single_source():
    coverage = coverage_for(["https://maison-test.invalid/a", "https://mt-museum.invalid/b"])
    assert coverage.strong_publishers == ["Maison Test"]  # two house domains = one publisher
    assert not coverage.sufficient and "house's own site" in coverage.note


def test_house_site_plus_one_independent_is_sufficient():
    coverage = coverage_for(["https://maison-test.invalid/a", "https://p2.invalid/b"])
    assert coverage.sufficient
    assert coverage.independent_publishers == ["P2"]
    assert "1 independent" in coverage.note


def test_two_independent_publishers_is_sufficient():
    coverage = coverage_for(["https://p1.invalid/a", "https://p2.invalid/b"])
    assert coverage.sufficient and coverage.note == "2 independent tier-1/2 publishers"
