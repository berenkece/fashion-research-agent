from datetime import date
from types import SimpleNamespace

import openai
import pytest

from src.agents.query_parser import (
    INSTRUCTIONS,
    ExtractedTarget,
    QueryExtraction,
    parse_query,
)
from src.llm.client import LLMError, OpenAIStructuredLLM
from src.models.query import Line, ResearchIntent, SeasonType
from src.utils.seasons import parse_period, relative_season, relative_season_offset

AS_OF = date(2026, 11, 30)


def target(**fields) -> ExtractedTarget:
    empty = dict.fromkeys(ExtractedTarget.model_fields)
    return ExtractedTarget(**{**empty, **fields})


def extraction(intent, *targets, topic=None, axes=(), relative=None) -> QueryExtraction:
    return QueryExtraction(
        in_scope=True, intent=intent, targets=list(targets), topic=topic,
        comparison_axes=list(axes), relative_time_text=relative,
    )


# What a well-behaved model returns for each query: only what the user wrote.
EXTRACTIONS = {
    "Dior Fall/Winter 2007": extraction("collection", target(brand="Dior", season_text="Fall/Winter 2007")),
    "Jonathan Anderson at Loewe": extraction("brand_director_era", target(brand="Loewe", director="Jonathan Anderson")),
    "Dior + John Galliano + Fall/Winter 2007": extraction(
        "collection", target(brand="Dior", director="John Galliano", season_text="Fall/Winter 2007")
    ),
    "Galliano Dior vs Anderson Dior": extraction(
        "comparison", target(brand="Dior", director="Galliano"), target(brand="Dior", director="Anderson")
    ),
    "Luxury fashion trends this season": extraction(
        "general_topic", topic="Luxury fashion trends", relative="this season"
    ),
    "Dior FW2016": extraction("collection", target(brand="Dior", season_text="FW2016")),
    "Dior FW2011": extraction("collection", target(brand="Dior", season_text="FW2011")),
    "Dior FW2025": extraction("collection", target(brand="Dior", season_text="FW2025")),
    "Dior + Galliano + FW2020": extraction("collection", target(brand="Dior", director="Galliano", season_text="FW2020")),
    "Dior Fall 2027": extraction("collection", target(brand="Dior", season_text="Fall 2027")),
    "Who is John Galliano?": extraction("person_profile", target(director="John Galliano")),
    "What was Dior like in the 1990s?": extraction("brand_period", target(brand="Dior", period_text="the 1990s")),
    "Who is Jonathan Anderson?": extraction("person_profile", target(director="Jonathan Anderson")),
    # Extra parser cases
    "Dior Pre-Fall 2027": extraction("collection", target(brand="Dior", season_text="Pre-Fall 2027")),
    "Dior this season": extraction("collection", target(brand="Dior"), relative="this season"),
    "Dior FW07": extraction("collection", target(brand="Dior", season_text="FW07")),
    "Dior in the 90s": extraction("brand_period", target(brand="Dior", period_text="the 90s")),
    "Dior FW1955": extraction("collection", target(brand="Dior", season_text="FW1955")),
    "Chanel FW2024": extraction("collection", target(brand="Chanel", season_text="FW2024")),
    "Dior couture FW2012": extraction("collection", target(brand="Dior", line="couture", season_text="FW2012")),
    "Galliano vs Anderson at Dior on silhouettes": extraction(
        "comparison", target(brand="Dior", director="Galliano"), target(brand="Dior", director="Anderson"),
        axes=["silhouettes"],
    ),
}


class FakeLLM:
    def __init__(self, responses=EXTRACTIONS, error: Exception | None = None):
        self.responses = responses
        self.error = error
        self.calls: list[dict] = []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.responses[kwargs["user_input"]]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("MODEL_FAST", "test-fast-model")
    monkeypatch.delenv("LLM_TEMPERATURE", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def parse(raw, llm=None):
    return parse_query(raw, as_of=AS_OF, llm=llm or FakeLLM())


# ------------------------------------------------------------ D13 end-to-end


@pytest.mark.parametrize(
    ("raw", "intent", "ids", "outcome"),
    [
        ("Dior Fall/Winter 2007", "collection", ["john-galliano"], "resolved"),
        ("Jonathan Anderson at Loewe", "brand_director_era", ["jonathan-anderson"], "resolved"),
        ("Dior + John Galliano + Fall/Winter 2007", "collection", ["john-galliano"], "resolved"),
        ("Dior FW2016", "collection", ["lucie-meier", "serge-ruffieux"], "resolved"),
        ("Dior FW2011", "collection", ["john-galliano"], "resolved"),
        ("Dior FW2025", "collection", ["maria-grazia-chiuri"], "resolved"),
        ("Dior + Galliano + FW2020", "collection", ["maria-grazia-chiuri"], "conflict"),
        ("Dior Fall 2027", "collection", ["jonathan-anderson"], "ambiguous"),
        ("Who is John Galliano?", "person_profile", ["john-galliano"], "resolved"),
        ("What was Dior like in the 1990s?", "brand_period", ["gianfranco-ferre", "john-galliano"], "resolved"),
        ("Who is Jonathan Anderson?", "person_profile", ["jonathan-anderson"], "resolved"),
    ],
)
def test_acceptance_queries_parse_and_resolve(raw, intent, ids, outcome):
    result = parse(raw)
    assert result.errors == []
    query = result.query
    assert query.intent == intent
    assert query.as_of_date == AS_OF
    assert query.targets[0].resolved_director_ids == ids
    assert query.targets[0].resolution_outcome == outcome


def test_collection_with_inferred_director_notes_inference():
    target_ = parse("Dior Fall/Winter 2007").query.targets[0]
    assert target_.director is None  # never filled in by the LLM
    assert target_.season_type == SeasonType.FW and target_.season_year == 2007
    assert target_.line == Line.WOMENSWEAR_RTW
    assert any("inferred from seed tenure" in note for note in target_.resolution_notes)


def test_comparison_keeps_one_target_per_side_with_default_axes():
    query = parse("Galliano Dior vs Anderson Dior").query
    assert query.intent == ResearchIntent.COMPARISON
    assert [t.director for t in query.targets] == ["John Galliano", "Jonathan Anderson"]
    assert [t.resolved_director_ids for t in query.targets] == [["john-galliano"], ["jonathan-anderson"]]
    assert len(query.comparison_axes) == 8  # brief §2.4 defaults


def test_comparison_keeps_explicit_axes():
    query = parse("Galliano vs Anderson at Dior on silhouettes").query
    assert query.comparison_axes == ["silhouettes"]


def test_general_topic_resolves_this_season_from_as_of_date():
    query = parse("Luxury fashion trends this season").query
    assert query.targets == []
    assert query.topic == "Luxury fashion trends"
    # 30 Nov 2026: the latest runway season shown is SS 2027 (Sep/Oct 2026).
    assert (query.season_context.season_type, query.season_context.year) == (SeasonType.SS, 2027)
    assert "SS 2027" in query.parse_notes[0]


def test_e5_fall_2027_is_flagged_ambiguous_with_both_candidates():
    target_ = parse("Dior Fall 2027").query.targets[0]
    assert target_.season_type is None
    assert target_.season_candidates == [SeasonType.PRE_FALL, SeasonType.FW]
    assert target_.season_year == 2027
    notes = " | ".join(target_.resolution_notes)
    assert "ambiguous" in notes
    assert "PRE_FALL 2027 → Jonathan Anderson" in notes and "FW 2027 → Jonathan Anderson" in notes


# -------------------------------------------------------------- normalizer


def test_dublin_pre_fall_infers_pre_collection_line():
    target_ = parse("Dior Pre-Fall 2027").query.targets[0]
    assert target_.season_type == SeasonType.PRE_FALL
    assert target_.line == Line.PRE_COLLECTION
    assert target_.resolved_director_ids == ["jonathan-anderson"]


def test_relative_season_applies_to_target_without_season():
    target_ = parse("Dior this season").query.targets[0]
    assert (target_.season_type, target_.season_year) == (SeasonType.SS, 2027)
    assert target_.resolved_director_ids == ["jonathan-anderson"]


def test_two_digit_year_is_resolved_and_flagged():
    target_ = parse("Dior FW07").query.targets[0]
    assert target_.season_year == 2007
    assert any("inferred from two-digit" in note for note in target_.resolution_notes)


def test_short_decade_resolves_against_as_of_date():
    target_ = parse("Dior in the 90s").query.targets[0]
    assert (target_.year_from, target_.year_to) == (1990, 1999)
    assert any("decade 1990s inferred" in note for note in target_.resolution_notes)


def test_resolver_fallback_updates_line_and_season():
    target_ = parse("Dior FW1955").query.targets[0]
    assert target_.line == Line.COUTURE
    assert target_.season_type == SeasonType.COUTURE_FW
    assert target_.resolved_director_ids == ["christian-dior"]


def test_couture_line_maps_plain_season():
    target_ = parse("Dior couture FW2012").query.targets[0]
    assert target_.season_type == SeasonType.COUTURE_FW
    assert target_.resolved_director_ids == ["raf-simons"]


def test_names_are_canonicalized_against_seed():
    target_ = parse("Dior + Galliano + FW2020").query.targets[0]
    assert target_.director == "John Galliano"
    assert any("matched seed director 'John Galliano'" in note for note in target_.resolution_notes)


def test_house_outside_seed_is_kept_not_dropped():
    result = parse("Chanel FW2024")
    target_ = result.query.targets[0]
    assert result.errors == []
    assert target_.brand == "Chanel"
    assert target_.season_type == SeasonType.FW and target_.season_year == 2024
    assert target_.resolution_outcome == "unknown_in_seed"
    assert target_.resolved_director_ids == []


# ---------------------------------------------------------- LLM call + errors


def test_llm_is_called_with_env_model_low_temperature_and_schema():
    llm = FakeLLM()
    parse("Dior FW2016", llm)
    (call,) = llm.calls
    assert call["model"] == "test-fast-model"
    assert call["temperature"] == 0.0
    assert call["schema"] is QueryExtraction
    assert call["instructions"] == INSTRUCTIONS
    assert call["user_input"] == "Dior FW2016"


def test_empty_temperature_setting_omits_temperature(monkeypatch):
    monkeypatch.setenv("LLM_TEMPERATURE", "")
    llm = FakeLLM()
    parse("Dior FW2016", llm)
    assert llm.calls[0]["temperature"] is None


def test_missing_model_env_is_an_error_not_a_crash(monkeypatch):
    monkeypatch.delenv("MODEL_FAST")
    llm = FakeLLM()
    result = parse("Dior FW2016", llm)
    assert result.query is None
    assert "MODEL_FAST" in result.errors[0]
    assert llm.calls == []


def test_missing_api_key_is_an_error_not_a_crash():
    result = parse_query("Dior FW2016", as_of=AS_OF)  # real client, no key -> no network call
    assert result.query is None
    assert "OPENAI_API_KEY" in result.errors[0]


def test_llm_failure_is_reported():
    result = parse("Dior FW2016", FakeLLM(error=LLMError("timeout")))
    assert result.query is None
    assert result.errors == ["query_parser: LLM extraction failed: timeout"]


def test_extraction_that_breaks_query_schema_is_reported():
    bad = {"Dior vs": extraction("comparison", target(brand="Dior"))}
    result = parse("Dior vs", FakeLLM(bad))
    assert result.query is None
    assert result.extraction is not None
    assert "comparison needs at least two targets" in result.errors[0]


def test_empty_query_is_rejected_without_llm_call():
    llm = FakeLLM()
    assert parse("   ", llm).errors == ["query_parser: empty query"]
    assert llm.calls == []


# ------------------------------------------------- OpenAI adapter (no network)


class FakeResponses:
    def __init__(self, parsed=None, error=None):
        self.parsed, self.error, self.kwargs = parsed, error, None

    def parse(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return SimpleNamespace(output_parsed=self.parsed)


def adapter(responses):
    return OpenAIStructuredLLM(client=SimpleNamespace(responses=responses))


def test_openai_adapter_uses_responses_parse():
    parsed = EXTRACTIONS["Dior FW2016"]
    responses = FakeResponses(parsed=parsed)
    result = adapter(responses).parse(
        model="m", instructions="i", user_input="u", schema=QueryExtraction, temperature=None
    )
    assert result is parsed
    assert responses.kwargs == {"model": "m", "instructions": "i", "input": "u", "text_format": QueryExtraction}


def test_openai_adapter_passes_temperature_when_set():
    responses = FakeResponses(parsed=EXTRACTIONS["Dior FW2016"])
    adapter(responses).parse(model="m", instructions="i", user_input="u", schema=QueryExtraction, temperature=0.0)
    assert responses.kwargs["temperature"] == 0.0


def test_openai_adapter_wraps_refusal_and_sdk_errors():
    with pytest.raises(LLMError, match="no structured output"):
        adapter(FakeResponses(parsed=None)).parse(
            model="m", instructions="i", user_input="u", schema=QueryExtraction, temperature=None
        )
    error = openai.OpenAIError("connection reset")
    with pytest.raises(LLMError, match="OpenAIError: connection reset"):
        adapter(FakeResponses(error=error)).parse(
            model="m", instructions="i", user_input="u", schema=QueryExtraction, temperature=None
        )


# ------------------------------------------------------- season / period utils


@pytest.mark.parametrize(
    ("month_date", "offset", "expected"),
    [
        (date(2026, 11, 30), 0, (SeasonType.SS, 2027)),
        (date(2026, 11, 30), -1, (SeasonType.FW, 2026)),
        (date(2026, 11, 30), 1, (SeasonType.FW, 2027)),
        (date(2026, 3, 15), 0, (SeasonType.FW, 2026)),
        (date(2026, 2, 1), 0, (SeasonType.SS, 2026)),
    ],
)
def test_relative_season(month_date, offset, expected):
    assert relative_season(month_date.year, month_date.month, offset) == expected


@pytest.mark.parametrize(
    ("text", "offset"),
    [("this season", 0), ("current season", 0), ("last season", -1), ("next season", 1), ("Dior FW2007", None)],
)
def test_relative_season_offset(text, offset):
    assert relative_season_offset(text) == offset


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("the 1990s", (1990, 1999, False)),
        ("2013-2025", (2013, 2025, False)),
        ("2013–2025", (2013, 2025, False)),
        ("since 2016", (2016, None, False)),
        ("until 2010", (None, 2010, False)),
        ("in 2016", (2016, 2016, False)),
        ("the 90s", (1990, 1999, True)),
        ("the 20s", (2020, 2029, True)),
        ("under Raf Simons", (None, None, False)),
    ],
)
def test_parse_period(text, expected):
    period = parse_period(text, reference_year=2026)
    assert (period.year_from, period.year_to, period.year_inferred) == expected
