"""Manual live evaluation of the query parser (D12). Hits the real OpenAI API.

Not part of the test suite. Needs OPENAI_API_KEY and MODEL_FAST in .env.

    uv run python scripts/live_eval.py            # all D13 queries
    uv run python scripts/live_eval.py "Dior FW2011"   # one ad-hoc query
"""

import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agents.query_parser import parse_query

# D13 acceptance queries with the parser-level checks each must pass.
CASES: list[tuple[str, dict]] = [
    ("Dior Fall/Winter 2007", {"intent": "collection", "ids": ["john-galliano"]}),
    ("Jonathan Anderson at Loewe", {"intent": "brand_director_era", "ids": ["jonathan-anderson"]}),
    ("Dior + John Galliano + Fall/Winter 2007", {"intent": "collection", "ids": ["john-galliano"], "outcome": "resolved"}),
    ("Galliano Dior vs Anderson Dior", {"intent": "comparison", "targets": 2}),
    ("Luxury fashion trends this season", {"intent": "general_topic", "season_context": True}),
    ("Dior FW2016", {"intent": "collection", "ids": ["lucie-meier", "serge-ruffieux"]}),
    ("Dior FW2011", {"intent": "collection", "ids": ["john-galliano"]}),
    ("Dior FW2025", {"intent": "collection", "ids": ["maria-grazia-chiuri"]}),
    ("Dior + Galliano + FW2020", {"intent": "collection", "outcome": "conflict"}),
    ("Dior Fall 2027", {"intent": "collection", "outcome": "ambiguous"}),
    ("Who is John Galliano?", {"intent": "person_profile", "ids": ["john-galliano"]}),
    ("What was Dior like in the 1990s?", {"intent": "brand_period", "ids": ["gianfranco-ferre", "john-galliano"]}),
    ("Who is Jonathan Anderson?", {"intent": "person_profile", "ids": ["jonathan-anderson"]}),
]


def check(result, expected: dict) -> list[str]:
    query = result.query
    if query is None:
        return [f"no query: {result.errors}"]
    failures = []
    first = query.targets[0] if query.targets else None
    if query.intent.value != expected["intent"]:
        failures.append(f"intent {query.intent.value} != {expected['intent']}")
    if "targets" in expected and len(query.targets) != expected["targets"]:
        failures.append(f"{len(query.targets)} targets != {expected['targets']}")
    if "ids" in expected and (first is None or first.resolved_director_ids != expected["ids"]):
        failures.append(f"ids {first.resolved_director_ids if first else None} != {expected['ids']}")
    if "outcome" in expected and (first is None or first.resolution_outcome != expected["outcome"]):
        failures.append(f"outcome {first.resolution_outcome if first else None} != {expected['outcome']}")
    if expected.get("season_context") and query.season_context is None:
        failures.append("season_context not set")
    return failures


def main() -> int:
    load_dotenv()
    as_of = date.today()
    cases = [(query, {}) for query in sys.argv[1:]] or CASES
    failed = 0
    for raw, expected in cases:
        result = parse_query(raw, as_of=as_of)
        failures = check(result, expected) if expected else ([] if result.query else result.errors)
        failed += bool(failures)
        print(f"\n{'FAIL' if failures else 'ok  '}  {raw}")
        for failure in failures:
            print(f"      ! {failure}")
        if result.query:
            print("      " + result.query.model_dump_json(exclude_defaults=True, indent=2).replace("\n", "\n      "))
    if expected_cases := [case for case in cases if case[1]]:
        print(f"\n{len(expected_cases) - failed}/{len(expected_cases)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
