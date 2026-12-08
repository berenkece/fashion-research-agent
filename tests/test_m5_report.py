"""M5: fashion_analysis (claims, checks, interpretation) and report_generator.

No network: search and LLM are fakes. Web claims are about the fictional
Maison Test house on `.invalid` domains; real houses appear only through
seed-derived facts (tenure data), never through invented claims.
"""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from src import cli
from src.agents import claims as claims_module
from src.agents import fashion_analyst, report_generator
from src.agents.claims import (
    ClaimChecker,
    ContentRules,
    claim_status,
    mark_show_date_conflicts,
    mark_tenure_conflicts,
    seed_freshness,
)
from src.agents.fashion_analyst import Models, humanize, run_analysis, tenure_groups
from src.agents.query_parser import ExtractedTarget, ParseResult, QueryExtraction
from src.agents.report_generator import build_report, render_markdown
from src.graph import workflow
from src.graph.workflow import WorkflowDeps, run_research
from src.llm.client import LLMError
from src.models.analysis import (
    AnalysisDraft,
    AnalysisResult,
    CareerEventDraft,
    ClaimDraft,
    ClaimExtraction,
    InterpretationDraft,
)
from src.models.collection import Source
from src.models.query import ResearchIntent, ResearchQuery, ResearchTarget, SeasonType
from src.reports.registry import GAPS, REFERENCES, REPORT_SPECS, ReportSpec
from src.resolvers.entity_resolver import EntityResolver, load_seed_file
from src.tools.web_search import SearchResult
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
    for name in ("LLM_TEMPERATURE", "OPENAI_API_KEY", "TAVILY_API_KEY", "SEARCH_PROVIDER", "CACHE_MODE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fixture_resolver():
    return EntityResolver(load_seed_file(FIXTURE))


@pytest.fixture(scope="module")
def seed_resolver():
    return EntityResolver()


def classifier_for(resolver) -> SourceClassifier:
    return SourceClassifier(TIERS, brands=resolver.seed.brands)


# ------------------------------------------------------------------- fakes


def draft(text, section, source_ids, kind="fact", designers=(), show_date=None, credited=(), event=None,
          venue=None) -> ClaimDraft:
    return ClaimDraft(text=text, section=section, kind=kind, source_ids=list(source_ids), designers=list(designers),
                      show_date=show_date, venue=venue, credited_designers=list(credited), career_event=event,
                      collection_house=None, collection_season=None, disagreement=None, designers_own_view=False)


def paragraph(section, text, claim_ids, group=None) -> InterpretationDraft:
    return InterpretationDraft(section=section, group=group, text=text, claim_ids=list(claim_ids))


class FakeLLM:
    """Answers by schema: parser extraction, claim extraction, interpretation."""

    def __init__(self, extraction=None, claims=None, analysis=None, fail=()):
        self.extraction = extraction
        self.claims = claims if claims is not None else []
        self.analysis = analysis if analysis is not None else []
        self.fail = set(fail)
        self.calls: list[dict] = []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        schema = kwargs["schema"]
        if schema.__name__ in self.fail:
            raise LLMError("model unavailable")
        if schema is QueryExtraction:
            return self.extraction
        if schema is ClaimExtraction:
            found = self.claims(kwargs["user_input"]) if callable(self.claims) else self.claims
            return ClaimExtraction(claims=found)
        if schema is AnalysisDraft:
            found = self.analysis(kwargs["user_input"]) if callable(self.analysis) else self.analysis
            return AnalysisDraft(paragraphs=found)
        raise AssertionError(schema)


class FakeSearch:
    name = "fake"

    def __init__(self, results):
        self.results = results

    def search(self, query, max_results=5, include_domains=None, exclude_domains=None):
        return [] if include_domains else self.results  # official-site and retry searches find nothing


def page(url, title, content, score=0.5) -> SearchResult:
    return SearchResult(title=title, url=url, content=content, score=score, provider="fake")


def extraction(intent, **target) -> QueryExtraction:
    fields = {**dict.fromkeys(ExtractedTarget.model_fields), **target}
    return QueryExtraction(in_scope=True, intent=intent, targets=[ExtractedTarget(**fields)], topic=None,
                           comparison_axes=[],
                           relative_time_text=None)


def run(raw, resolver, llm, search):
    deps = WorkflowDeps(llm=llm, search=search, resolver=resolver, classifier=classifier_for(resolver))
    return run_research(raw, as_of=AS_OF, deps=deps)


FW2010_PAGES = [
    page("https://press-one.invalid/fall-2010/maison-test", "Maison Test Fall 2010 review",
         "Maison Test showed its Fall 2010 collection in Paris on 3 March 2010 with tailored coats."),
    page("https://press-two.invalid/fall-2010/maison-test", "Maison Test Fall 2010",
         "The Fall 2010 Maison Test show in Paris featured tailored coats in grey wool."),
    page("https://www.maison-test.invalid/shows/fall-2010", "Maison Test Fall 2010 show",
         "The house describes Fall 2010 as a celebration of its tailoring heritage."),
]


def source_id(prompt: str, publisher: str) -> str:
    """The id the validator gave a publisher's page, read from the extraction prompt."""
    import re

    return re.search(r"\[(S\d+)\] " + re.escape(publisher) + " ", prompt).group(1)


def claim_id(prompt: str, text: str) -> str:
    """The id the analysis gave a claim, read from the interpretation prompt."""
    import re

    return re.search(r"(C\d+) \[[^\]]*\] \([^)]*\) " + re.escape(text), prompt).group(1)


def fw2010_claims(prompt):
    one, two, house = (source_id(prompt, p) for p in ("Press One", "Press Two", "Maison Test"))
    return [
        draft("The collection was shown in Paris.", "Collection Overview", [one, two]),
        draft("Tailored coats in grey wool featured prominently.", "Design Language", [two, house]),
        draft("The show celebrated the house's tailoring heritage.", "Creative Direction", [house], kind="opinion"),
        draft("Critics found the tailoring precise.", "Critical Analysis", [one], kind="opinion"),
        draft("Ghost claim citing an unknown source.", "Design Language", ["S99"]),
    ]


def fw2010_llm(**kwargs) -> FakeLLM:
    return FakeLLM(
        extraction=extraction("collection", brand="Maison Test", season_text="FW2010"),
        claims=fw2010_claims,
        analysis=lambda prompt: [paragraph(
            "Critical Analysis", "The collection leaned on the house's tailoring codes.",
            [claim_id(prompt, "The show celebrated"), claim_id(prompt, "Critics found")],
        )],
        **kwargs,
    )


# ---------------------------------------------------------- status rules (D8)


def sources_fixture() -> dict[str, Source]:
    at = datetime(2026, 11, 30, tzinfo=UTC)

    def make(i, publisher, tier, kind):
        return Source(source_id=i, title="t", publisher=publisher, url=f"https://{i}.invalid", source_type=kind,
                      tier=tier, retrieved_at=at)

    return {"S1": make("S1", "Press One", 1, "press"), "S2": make("S2", "Press Two", 2, "press"),
            "S3": make("S3", "Maison Test", 1, "official"), "S4": make("S4", "Maison Test", 1, "official"),
            "S5": make("S5", "blog.invalid", 3, "web")}


@pytest.mark.parametrize(
    ("ids", "status"),
    [
        (["S1", "S2"], "verified"),
        (["S1", "S3"], "verified"),  # house + one independent
        (["S3", "S4"], "single_source"),  # the house alone, even on two domains
        (["S1"], "single_source"),
        (["S1", "S5"], "single_source"),
        (["S5"], "unverified"),
    ],
)
def test_claim_status_rules(ids, status):
    assert claim_status(ids, sources_fixture()) == status


def checker(**overrides) -> ClaimChecker:
    contents = {"S1": "Maison Test showed its Fall 2010 collection in Paris on 3 March 2010 with tailored coats."}
    return ClaimChecker(sources=sources_fixture(), contents=overrides.pop("contents", contents),
                        sections=["Collection Overview", "Critical Analysis"], default_section="Collection Overview",
                        **overrides)


def test_checker_drops_unsourced_and_labels_opinions():
    check = checker()
    allowed = {"S1", "S2", "S3"}
    assert check.check(draft("x", "Collection Overview", ["S8"]), "T1", allowed) is None
    house = check.check(draft("The house calls it a milestone.", "Critical Analysis", ["S3"], kind="opinion"), "T1",
                        allowed)
    critic = check.check(draft("A critic praised it.", "critical analysis", ["S1", "S3"], kind="opinion"), "T1",
                         allowed)
    assert (house.claim.kind, house.claim.attribution) == ("interpretation", "house")
    assert (critic.claim.attribution, critic.section) == ("critic", "Critical Analysis")
    fact = check.check(draft("Shown in Paris.", "Unknown section", ["S1", "S1", "S2"]), "T1", allowed)
    assert fact.claim.source_ids == ["S1", "S2"] and fact.section == "Collection Overview"
    assert len(check.dropped) == 1


@pytest.mark.parametrize(
    "text",
    [
        "The designer was arrested after the show.",
        "Allegations followed the designer's exit.",
        'The designer said "this is the end of an era for the house".',
        "Maison Test showed its Fall 2010 collection in Paris on 3 March 2010 with tailored coats.",  # copied
    ],
)
def test_content_rules_drop_claims(text):
    check = checker()
    assert check.check(draft(text, "Collection Overview", ["S1"]), "T1", {"S1"}) is None
    assert "content rule (D11)" in check.dropped[0]


def test_content_rules_come_from_config():
    rules = claims_module.load_content_rules()
    assert "allegation" in rules.excluded_terms and rules.max_copied_words == 12
    strict = checker(rules=ContentRules(excluded_terms=["coats"]))
    assert strict.check(draft("Coats featured.", "Collection Overview", ["S1"]), "T1", {"S1"}) is None


# --------------------------------------------------------- cross-claim checks


def test_the_designers_own_view_is_labelled_as_such():
    from src.agents.report_generator import _claim_line

    said = draft("The founder sees a coat as architecture.", "Collection Overview", ["S3"])
    unsaid = draft("The collection drew on a painter's palette.", "Collection Overview", ["S3"])
    fact = checker().check(unsaid.model_copy(update={"designers_own_view": True}), "T1", {"S3"})
    assert (fact.claim.kind, fact.claim.attribution) == ("fact", None)  # nobody is quoted: a plain fact
    kept = checker().check(said.model_copy(update={"designers_own_view": True}), "T1", {"S3"})
    assert (kept.claim.kind, kept.claim.attribution) == ("interpretation", "designer")
    assert _claim_line(kept.claim, sources_fixture()).startswith("- *Designer's view:* ")


def test_named_collections_leave_out_another_designers_season(fixture_resolver):
    """Found live (2026-12-08): a review of a house's later season still names the former designer."""
    from src.agents.claims import named_collections
    from src.models.research import EvidenceItem

    sources = sources_fixture()

    def item(source_id, title, content=""):
        return EvidenceItem(source=sources[source_id].model_copy(update={"title": title}), task_ids=["T1"], content=content)

    items = [item("S5", "Best moments", "Spring 2005 and Fall 2010 stood out."),
             item("S1", "Maison Test Fall 2010 review"), item("S2", "Maison Test Couture Fall 2022 review")]

    def names(ids, **period):
        return named_collections(items, fixture_resolver, ids, ["Maison Test"], AS_OF, **period)

    founder = names({"founder"})
    assert founder[0].endswith("[S5][S1]") and "2010" in founder[0]  # best sourced first
    assert any("2005" in line for line in founder) and not any("2022" in line for line in founder)
    assert any("2022" in line for line in names({"successor"}))
    assert [line for line in names(set(), year_from=2000, year_to=2009) if "2005" not in line] == []


def test_another_designers_collection_is_dropped(fixture_resolver):
    from src.agents.claims import drop_other_designers_collections

    def claim(house, season):
        base = draft("A collection with long coats.", "Collection Overview", ["S1"])
        return checker().check(base.model_copy(update={"collection_house": house, "collection_season": season}),
                               "T1", {"S1"})

    claims = [claim("Maison Test", "Fall 2010"), claim("Maison Test", "Fall 2022 Couture"),
              claim("Unknown House", "Fall 2022"), claim(None, None)]
    kept, dropped = drop_other_designers_collections(claims, fixture_resolver, {"founder"}, AS_OF)
    assert kept == [claims[0], claims[2], claims[3]]  # unknown houses are not judged
    assert dropped == ["T1: another designer's collection (tenure data): Maison Test Fall 2022 Couture"]
    # Period reports: each claim against the designers it names.
    claims[1].designers = ["Founder Designer"]
    claims[0].designers = ["Founder Designer"]
    assert drop_other_designers_collections(claims, fixture_resolver, set(), AS_OF)[0] == kept


def test_a_dismissal_uses_the_neutral_verb():
    from src.models.analysis import CareerEventDraft

    event = CareerEventDraft(person="A. Person", house="Maison Test", event="dismissed", date="2011")
    kept = checker().check(draft("A. Person was fired from Maison Test in 2011.", "Overview", ["S1"], event=event),
                           "T1", {"S1"})
    assert kept.claim.text == "A. Person was dismissed from Maison Test in 2011."
    other = checker().check(draft("The vases were fired in a kiln.", "Overview", ["S1"]), "T1", {"S1"})
    assert other.claim.text == "The vases were fired in a kiln."


def test_a_longer_house_name_is_the_same_house():
    from src.reports.header import _known_house

    assert _known_house("Maison Test Couture", ["Maison Test"]) == "Maison Test"
    assert _known_house("Maison Tester", ["Maison Test"]) == "Maison Tester"


def with_disagreement(source_ids, value, kind="fact"):
    from src.models.analysis import DisagreementDraft

    base = draft("The founder graduated in 1978.", "Overview", ["S1", "S2"], kind=kind)
    return base.model_copy(update={"disagreement": DisagreementDraft(source_ids=source_ids, value=value)})


def test_sources_that_disagree_make_a_fact_conflicting():
    """Found live (2026-12-08): two graduation years in the sources, one shown as verified."""
    check = checker(contents={"S3": "The founder graduated in 1975 in Paris."})
    kept = check.check(with_disagreement(["S3"], "1975"), "T1", {"S1", "S2", "S3"})
    assert kept.claim.status == "conflicting" and kept.claim.source_ids == ["S1", "S2"]
    assert check.conflicts == ["Conflict — The founder graduated in 1978 [S1][S2]; [S3] says 1975 instead."]


@pytest.mark.parametrize("source_ids, value, kind", [
    (["S3"], "1971", "fact"),  # not in that source's page
    (["S9"], "1975", "fact"),  # unknown source
    (["S1"], "1975", "fact"),  # the claim's own source
    (["S3"], "1978", "fact"),  # the same value
    (["S3"], "", "fact"),
    (["S3"], "1975", "opinion"),  # critics may differ
])
def test_a_disagreement_must_be_in_the_source(source_ids, value, kind):
    check = checker(contents={"S1": "1975", "S3": "The founder graduated in 1975; a shop opened in 1978."})
    kept = check.check(with_disagreement(source_ids, value, kind), "T1", {"S1", "S2", "S3"})
    assert kept.claim.status != "conflicting" and check.conflicts == []


def test_show_date_conflict_marks_claims_and_reports_it():
    check = checker()
    one = check.check(draft("Shown on 3 March.", "Collection Overview", ["S1"], show_date="2010-03-03"), "T1", {"S1"})
    two = check.check(draft("Shown on 4 March.", "Collection Overview", ["S2"], show_date="2010-03-04"), "T1", {"S2"})
    gaps = mark_show_date_conflicts([one, two], "Maison Test FW 2010")
    assert one.claim.status == two.claim.status == "conflicting"
    assert gaps == [
        "Conflict — sources give different show dates for Maison Test FW 2010: 2010-03-03 [S1]; 2010-03-04 [S2]."
    ]
    same = check.check(draft("Shown on 3 March.", "Collection Overview", ["S2"], show_date="2010-03-03"), "T1", {"S2"})
    assert mark_show_date_conflicts([same], "x") == []


def test_tenure_conflict_keeps_the_seed(fixture_resolver):
    check = checker()
    item = check.check(draft("Designed by Successor Designer.", "Collection Overview", ["S1"],
                             credited=["Successor Designer"]), "T1", {"S1"})
    gaps = mark_tenure_conflicts([item], fixture_resolver, ["founder"], "Maison Test FW 2010")
    assert item.claim.status == "conflicting"
    assert gaps[0].startswith("Conflict — [S1] credits Successor Designer with Maison Test FW 2010")
    assert "Tenure data is kept" in gaps[0]
    ok = check.check(draft("Designed by Founder Designer.", "Collection Overview", ["S1"],
                           credited=["Founder Designer"]), "T1", {"S1"})
    assert mark_tenure_conflicts([ok], fixture_resolver, ["founder"], "x") == []


def test_seed_freshness(fixture_resolver):
    check = checker()

    def event_claim(person, event, when):
        return check.check(draft("A career event.", "Collection Overview", ["S1"],
                                 event=CareerEventDraft(person=person, house="Maison Test", event=event, date=when)),
                           "T1", {"S1"})

    newer = event_claim("Successor Designer", "appointed", "2027-01-15")
    unknown_person = event_claim("New Designer", "appointed", "2027-02")
    old = event_claim("Successor Designer", "left", "2024-08-31")  # before last_verified
    gaps = seed_freshness([newer, unknown_person, old], fixture_resolver)
    assert len(gaps) == 2 and all(g.startswith("Seed may be out of date") for g in gaps)
    assert "2027-02-01" in gaps[1] and "last verified on 2026-11-30" in gaps[1]


# ------------------------------------------------------------ graph end to end


def test_collection_report_end_to_end(fixture_resolver):
    llm = fw2010_llm()
    state = run("Maison Test FW2010", fixture_resolver, llm, FakeSearch(FW2010_PAGES))
    assert state.errors == []
    report = state.report
    sections = {s.title: s for s in report.sections}
    assert [s.title for s in report.sections] == REPORT_SPECS[ResearchIntent.COLLECTION].sections

    overview = sections["Collection Overview"].claims
    assert overview[0].text == "The collection was shown in Paris." and overview[0].status == "verified"
    design = sections["Design Language"].claims
    assert [c.status for c in design] == ["verified"]  # press + house = verified; ghost claim dropped
    assert sections["Creative Direction"].claims[0].attribution == "house"
    assert sections["Historical Context"].claims[0].origin == "seed"
    ids = {s.publisher: s.source_id for s in report.sources}
    one, two, house = ids["Press One"], ids["Press Two"], ids["Maison Test"]
    analysis = sections["Critical Analysis"].analysis
    assert len(analysis) == 1 and analysis[0].origin == "ai" and analysis[0].source_ids == [house, one]

    assert {s.publisher for s in report.sources} >= {"Press One", "Press Two", "Maison Test"}
    assert any(s.source_type == "seed" for s in report.sources)
    assert state.analysis.dropped == ["T1: no valid source id: Ghost claim citing an unknown source."]

    # Extraction and analysis used the env models; extraction saw the counted sources only.
    by_schema = {call["schema"]: call for call in llm.calls}
    assert by_schema[ClaimExtraction]["model"] == "test-fast-model"
    assert by_schema[AnalysisDraft]["model"] == "test-smart-model"
    assert "[S1] Press One (tier 1, press)" in by_schema[ClaimExtraction]["user_input"]

    text = render_markdown(report)
    assert f"- The collection was shown in Paris. [{one}][{two}] — *verified*" in text
    assert f"*House framing (Maison Test):* The show celebrated the house's tailoring heritage. [{house}]" in text
    assert f"*Critic's view:* Critics found the tailoring precise. [{one}]" in text
    assert "### Analysis (AI interpretation)" in text and f"*(based on [{house}][{one}])*" in text
    assert "## Gaps & Conflicts" in text and "## References" in text
    assert "tenure data" in text


def test_report_is_built_when_claim_extraction_fails(fixture_resolver):
    state = run("Maison Test FW2010", fixture_resolver, fw2010_llm(fail={"ClaimExtraction"}),
                FakeSearch(FW2010_PAGES))
    report = state.report
    assert any("claim extraction failed for T1" in e for e in report.errors)
    sections = {s.title: s for s in report.sections}
    assert sections["Historical Context"].claims  # seed facts still there
    assert "Some steps failed, so this report may be incomplete (see Errors)." in report.gaps_and_conflicts
    assert "## Errors" in render_markdown(report)


def test_report_without_search(fixture_resolver):
    deps = WorkflowDeps(llm=fw2010_llm(), search=None, resolver=fixture_resolver,
                        classifier=classifier_for(fixture_resolver), search_unavailable="TAVILY_API_KEY is not set")
    state = run_research("Maison Test FW2010", as_of=AS_OF, deps=deps)
    assert state.report is not None
    assert "No analysis: there are no sourced claims to interpret." in state.report.gaps_and_conflicts
    assert state.errors == ["web_research: search unavailable: TAVILY_API_KEY is not set"]


def test_missing_model_is_reported_only_when_needed(fixture_resolver, monkeypatch):
    monkeypatch.delenv("MODEL_SMART")
    state = run("Maison Test FW2010", fixture_resolver, fw2010_llm(), FakeSearch(FW2010_PAGES))
    assert state.errors == ["fashion_analysis: MODEL_SMART is not set; no AI interpretation"]
    assert state.report.sections[1].claims  # facts still extracted with MODEL_FAST


def test_interpretation_is_checked(fixture_resolver):
    llm = fw2010_llm()
    def analysis(prompt):
        known = claim_id(prompt, "Critics found")
        return [
            paragraph("Critical Analysis", "Grounded paragraph.", [known, "C99"], group="Not a group"),
            paragraph("Critical Analysis", "Paragraph with no valid claims.", ["C99"]),
            paragraph("Design Language", "Not an analysis section.", [known]),
            paragraph("Critical Analysis", "The designer was arrested.", [known]),
        ]

    llm.analysis = analysis
    state = run("Maison Test FW2010", fixture_resolver, llm, FakeSearch(FW2010_PAGES))
    paragraphs = state.analysis.interpretations
    assert [p.claim.text for p in paragraphs] == ["Grounded paragraph."]
    assert paragraphs[0].group is None
    assert len([d for d in state.analysis.dropped if d.startswith("interpretation")]) == 3


# ---------------------------------------------------------- period split (D6)


PERIOD_PAGES = [
    page(f"https://press-{n}.invalid/maison-test-history", "Maison Test history", "Maison Test in 2012 and 2022")
    for n in ("one", "two")
] + [page(f"https://blog-{n}.invalid/maison-test", "Maison Test", "Maison Test 2013") for n in range(3)]


def period_claims(_input):
    return [
        draft("The founder expanded menswear.", "Key collections", ["S1", "S3", "S4"], designers=["Founder Designer"]),
        draft("The successor reopened couture.", "Key collections", ["S2"], designers=["Successor Designer"]),
        draft("The house grew overall.", "Key collections", ["S5"], designers=[]),
    ]


def test_period_report_is_split_by_tenure(fixture_resolver):
    llm = FakeLLM(extraction=extraction("brand_period", brand="Maison Test", period_text="2010-2022"),
                  claims=period_claims,
                  analysis=lambda prompt: [paragraph("Design language of the period", "Two distinct eras.",
                                                     [claim_id(prompt, "The founder expanded")],
                                                     group="Founder Designer (2010–2015)")])
    state = run("Maison Test 2010-2022", fixture_resolver, llm, FakeSearch(PERIOD_PAGES))
    sections = {s.title: s for s in state.report.sections}
    key = sections["Key collections"]
    assert key.claims == []  # never blended: every claim sits under a tenure or the catch-all
    assert [s.title for s in key.subsections] == [
        "Founder Designer (2010–2015)", "Successor Designer (2021–2022)", "Across the period",
    ]
    assert [c.text for c in key.subsections[1].claims] == ["The successor reopened couture."]
    assert sections["Design language of the period"].subsections[0].analysis[0].text == "Two distinct eras."
    uneven = [g for g in state.report.gaps_and_conflicts if g.startswith("Evidence is uneven between tenures")]
    assert uneven and "Founder Designer (2010–2015): 3 source(s)" in uneven[0]
    assert "### Founder Designer (2010–2015)" in render_markdown(state.report)


def test_tenure_groups_merge_lines_per_director(fixture_resolver):
    resolution = fixture_resolver.resolve(ResearchTarget(brand="Maison Test", year_from=2010, year_to=2025))
    labels = [label for label, _ in tenure_groups(resolution.tenures)]
    assert labels == ["Founder Designer (2010–2025)", "Successor Designer (2021–2024)"]  # clipped to the period


# --------------------------------------------------------- seed facts and D1


def analysis_for(query, resolver) -> AnalysisResult:
    from src.agents.query_parser import resolve_targets

    resolutions = resolve_targets(query, resolver)
    result, _ = run_analysis(query, resolutions, None, [], resolver, SourceClassifier(brands=resolver.seed.brands),
                             FakeLLM(), Models(fast="f", smart="s", temperature=0))
    return result


def test_e2_seed_fact_states_the_dismissal(seed_resolver):
    query = ResearchQuery(raw_query="Dior FW2011", intent=ResearchIntent.COLLECTION, as_of_date=AS_OF,
                          targets=[ResearchTarget(brand="Dior", season_type=SeasonType.FW, season_year=2011)])
    result = analysis_for(query, seed_resolver)
    texts = [c.claim.text for c in result.claims]
    dismissal = next(c for c in result.claims if c.claim.text.startswith("Dior dismissed John Galliano"))
    assert dismissal.section == "Historical Context" and dismissal.claim.origin == "seed"
    source = next(s for s in result.seed_sources if s.source_id == dismissal.claim.source_ids[0])
    assert "washingtontimes.com" in source.url and source.source_type == "seed"
    assert not any("(source:" in text or "left Dior" in text for text in texts)
    assert any("womenswear ready-to-wear" in text for text in texts)  # codes made readable


def test_a_dismissal_is_never_softened(seed_resolver):
    """Found live (2026-12-08): a house's own page says the designer "leaves"."""
    from src.agents.claims import drop_softened_dismissals
    from src.models.analysis import CareerEventDraft

    query = ResearchQuery(raw_query="q", intent=ResearchIntent.PERSON_PROFILE, as_of_date=AS_OF,
                          targets=[ResearchTarget(director="John Galliano")])
    result = analysis_for(query, seed_resolver)
    stated = next(c for c in result.claims if c.career_event)
    assert stated.claim.text == "Dior dismissed John Galliano on 1 March 2011." and stated.claim.origin == "seed"
    assert (stated.career_event.event, stated.career_event.when.year) == ("dismissed", 2011)

    def exit_claim(person, house, year):
        event = CareerEventDraft(person=person, house=house, event="left", date=year)
        return checker().check(draft("The designer left.", "Collection Overview", ["S1"], event=event), "T1", {"S1"})

    claims = [exit_claim("John Galliano", "Dior", "2011"), exit_claim("Jonathan Anderson", "Loewe", "2025")]
    kept, dropped = drop_softened_dismissals(claims, seed_resolver)
    assert kept == claims[1:] and "softens a dismissal" in dropped[0]


def test_g2_who_led_the_house_lists_both_tenures_in_order(seed_resolver):
    query = ResearchQuery(raw_query="Dior in the 1990s", intent=ResearchIntent.BRAND_PERIOD, as_of_date=AS_OF,
                          targets=[ResearchTarget(brand="Dior", year_from=1990, year_to=1999)])
    result = analysis_for(query, seed_resolver)
    led = [c.claim.text for c in result.claims if c.section == "Who led the house"]
    assert led[0].startswith("Gianfranco Ferré: 1990–1996") and led[1].startswith("John Galliano: 1996–1999")
    assert any("menswear: no tenure in seed" in gap for gap in result.gaps)


def test_announced_collection_notice(fixture_resolver):
    query = ResearchQuery(raw_query="Maison Test SS2028", intent=ResearchIntent.COLLECTION, as_of_date=AS_OF,
                          targets=[ResearchTarget(brand="Maison Test", season_type=SeasonType.SS, season_year=2028)])
    result = analysis_for(query, fixture_resolver)
    expected = (
        "Maison Test Spring/Summer 2028 is not shown yet as of 2026-11-30: it is an announced collection. "
        "No looks or reviews exist yet; this report covers the announcement and context."
    )
    assert result.notices == [expected]


def test_humanize_codes():
    assert humanize("womenswear_rtw FW 2011; COUTURE_FW 2011 (creative_director)") == \
        "womenswear ready-to-wear FW 2011; Couture FW 2011 (creative director)"


# --------------------------------------------------------------- every intent


@pytest.mark.parametrize("intent", list(ResearchIntent))
def test_every_intent_renders_a_report_with_gaps_and_references(intent):
    targets = {
        ResearchIntent.GENERAL_TOPIC: [],
        ResearchIntent.COMPARISON: [ResearchTarget(brand="Maison Test"), ResearchTarget(brand="Other House")],
    }.get(intent, [ResearchTarget(brand="Maison Test")])
    query = ResearchQuery(raw_query="q", intent=intent, targets=targets, as_of_date=AS_OF,
                          topic="Couture" if intent == ResearchIntent.GENERAL_TOPIC else None)
    report = build_report(query, AnalysisResult(), [], None, [], [])
    text = render_markdown(report)
    assert f"## {GAPS}" in text and f"## {REFERENCES}" in text
    assert [s.title for s in report.sections] == REPORT_SPECS[intent].sections


def test_report_spec_requires_gaps_and_guides():
    with pytest.raises(ValueError, match="Gaps & Conflicts"):
        ReportSpec(intent=ResearchIntent.COLLECTION, sections=["A", REFERENCES], research_tasks=[])
    with pytest.raises(ValueError, match="needs a guide"):
        ReportSpec(intent=ResearchIntent.COLLECTION, sections=["A", GAPS, REFERENCES], research_tasks=[])


@pytest.mark.parametrize("module", [claims_module, fashion_analyst, report_generator])
def test_analysis_modules_have_no_house_names(module):
    text = Path(module.__file__).read_text(encoding="utf-8").casefold()
    for name in ("dior", "loewe", "galliano", "anderson", "chanel"):
        assert name not in text


# --------------------------------------------------------------------- CLI


def test_cli_prints_the_report_by_default(fixture_resolver, monkeypatch, capsys):
    state = run("Maison Test FW2010", fixture_resolver, fw2010_llm(), FakeSearch(FW2010_PAGES))
    monkeypatch.setattr(cli, "run_research", lambda raw, as_of=None: state)
    assert cli.main(["Maison Test FW2010"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Maison Test · Fall/Winter 2010")
    assert "## Gaps & Conflicts" in out
    assert cli.main(["Maison Test FW2010", "--trace"]) == 0
    trace = capsys.readouterr().out
    assert "Research plan" in trace and "Analysis: 4 sourced claim(s)" in trace


def test_parser_failure_still_ends_cleanly(fixture_resolver, monkeypatch):
    monkeypatch.setattr(workflow, "parse_query", lambda *a, **k: ParseResult(query=None, errors=["parse failed"]))
    state = run("x", fixture_resolver, FakeLLM(), FakeSearch([]))
    assert state.report is None and state.errors == ["parse failed"]
