"""Live run of the search layer only (planner → Tavily → validator), no LLM.

The parsed query is built by hand (what the M3 parser produces for these
questions), then the real graph nodes run: entity_resolver → research_planner →
web_research → evidence_validator, with the graph's own retry routing. Every Tavily
response is saved to tests/fixtures/live_search/<label>/<slug>.json, without the article
text: only the names, years and season words the validator looks for are kept.
The label keeps captures apart: `m4/` is the baseline the regression tests use.

Needs TAVILY_API_KEY in .env. Uses Tavily credits; does not use the cache.

    uv run python scripts/live_search_capture.py --label m4_1
    uv run python scripts/live_search_capture.py --label adhoc "Dior FW2007"
"""

import argparse
import json
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.graph.state import ResearchState
from src.graph.workflow import Nodes, WorkflowDeps
from src.models.query import ResearchIntent, ResearchQuery, ResearchTarget, SeasonType
from src.resolvers.entity_resolver import EntityResolver
from src.tools.web_search import TavilySearchProvider
from src.utils.source_utils import SourceClassifier

FIXTURES_DIR = ROOT / "tests" / "fixtures" / "live_search"
NOTE = ("Tavily /search responses captured live; parsed query built by hand (no LLM). Article text removed: "
        "`content` lists only the names, years and season words found in it, padded with dots to the original length (the validator keeps the longer of two copies of a page).")
_PERIOD_WORDS = (r"(?:19|20)\d{2}(?:['’]?s)?|['’]?\d0['’]?s|(?:fw|aw|ss)\s?\d{2,4}|(?:twenties|thirties|forties|fifties|"
                 r"sixties|seventies|eighties|nineties)|pre-fall|fall|autumn|winter|spring|summer|resort|cruise|couture|"
                 r"menswear|ready-to-wear")
APPEND_FIELDS = {"search_results", "errors"}  # operator.add reducers in ResearchState


def hand_parsed(raw: str, as_of: date) -> ResearchQuery:
    """What the M3 parser yields for these questions (see test_m3_query_parser)."""
    if raw == "Dior FW2007":
        target = ResearchTarget(brand="Dior", season_type=SeasonType.FW, season_year=2007)
        intent = ResearchIntent.COLLECTION
    elif raw == "Dior FW2016":
        target = ResearchTarget(brand="Dior", season_type=SeasonType.FW, season_year=2016)
        intent = ResearchIntent.COLLECTION
    elif raw == "Who is John Galliano?":
        target = ResearchTarget(director="John Galliano")
        intent = ResearchIntent.PERSON_PROFILE
    elif raw == "Dior in the 1990s":
        target = ResearchTarget(brand="Dior", year_from=1990, year_to=1999)
        intent = ResearchIntent.BRAND_PERIOD
    else:
        raise ValueError(raw)
    return ResearchQuery(raw_query=raw, intent=intent, targets=[target], as_of_date=as_of)


QUERIES = ["Dior FW2007", "Dior FW2016", "Who is John Galliano?", "Dior in the 1990s"]


def keywords_only(text: str, resolver: EntityResolver) -> str:
    """What the validator needs from a page, without its prose (the articles are not ours to publish)."""
    names = {n for b in resolver.seed.brands for n in b.all_names()}
    names |= {n for d in resolver.seed.directors for n in (d.name, *d.aliases)}
    listed = "|".join(sorted(map(re.escape, names), key=len, reverse=True))
    found = re.findall(rf"(?<!\w)(?:{listed}|{_PERIOD_WORDS})(?!\w)|(?<!\d)(?:19|20)\d{{2}}(?!\d)", text, re.IGNORECASE)
    return " · ".join(dict.fromkeys(found)).ljust(len(text), ".")


def without_articles(calls: list[dict], resolver: EntityResolver) -> list[dict]:
    for call in calls:
        for result in call["response"].get("results", []):
            result["content"] = keywords_only(result.get("content") or "", resolver)
            result["raw_content"] = None
    return calls


class RecordingClient:
    """httpx2 client wrapper that keeps each raw Tavily request body + response JSON."""

    def __init__(self) -> None:
        import httpx2

        self._client = httpx2.Client(timeout=30.0)
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, json: dict, headers: dict) -> Any:
        response = self._client.post(url, json=json, headers=headers)
        try:
            body = response.json()
        except ValueError:
            body = {"_non_json_body": response.text}
        # Request body only: the Authorization header (API key) is never stored.
        self.calls.append({"request": json, "status_code": response.status_code, "response": body})
        return response


class NoLLM:
    def parse(self, **_: Any) -> Any:
        raise RuntimeError("LLM must not be called in this run")


def apply(state: ResearchState, update: dict) -> ResearchState:
    data = state.model_dump()
    for key, value in update.items():
        data[key] = (data[key] + value) if key in APPEND_FIELDS else value
    return ResearchState.model_validate(data)


def run(raw: str, as_of: date, resolver: EntityResolver, classifier: SourceClassifier, out_dir: Path) -> dict:
    recorder = RecordingClient()
    deps = WorkflowDeps(llm=NoLLM(), search=TavilySearchProvider(client=recorder), resolver=resolver,
                        classifier=classifier)
    nodes = Nodes(deps)
    state = ResearchState(raw_query=raw, as_of_date=as_of, query=hand_parsed(raw, as_of))
    state = apply(state, nodes.entity_resolver(state))
    state = apply(state, nodes.research_planner(state))

    rounds: list[dict] = []
    while True:
        before = len(recorder.calls)
        state = apply(state, nodes.web_research(state))
        for call in recorder.calls[before:]:
            call["round"] = state.research_round - 1
        state = apply(state, nodes.evidence_validator(state))
        rounds.append({
            "round": state.research_round - 1,
            "coverage": [c.model_dump() for c in state.coverage],
            "pending_task_ids": list(state.pending_task_ids),
        })
        if nodes.after_validator(state) != "web_research":
            break

    # Map each raw call back to its task (queries are unique per plan round).
    task_of = {(r, q): t.task_id for t in state.plan.tasks for r, qs in enumerate(t.query_rounds) for q in qs}
    for call in recorder.calls:
        call["task_id"] = task_of.get((call["round"], call["request"]["query"]))

    fixture = {
        "raw_query": raw,
        "as_of_date": as_of.isoformat(),
        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "provider": "tavily",
        "note": NOTE,
        "parsed_query": state.query.model_dump(mode="json"),
        "calls": without_articles(recorder.calls, resolver),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{slug(raw)}.json"
    path.write_text(json.dumps(fixture, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "raw_query": raw,
        "fixture": str(path.relative_to(ROOT)),
        "resolution": [r.model_dump(mode="json", exclude={"tenures"}) for r in state.resolutions],
        "plan": state.plan.model_dump(mode="json"),
        "retrieved": [
            {"task_id": r.task_id, "round": r.round, "query": r.query, "url": r.result.url, "title": r.result.title,
             "score": r.result.score, "published_date": str(r.result.published_date),
             "tier": classifier.classify(r.result.url).tier, "publisher": classifier.classify(r.result.url).publisher,
             "blocked": classifier.classify(r.result.url).blocked_reason}
            for r in state.search_results
        ],
        "evidence": [
            {"id": e.source.source_id, "tier": e.source.tier, "publisher": e.source.publisher, "url": e.source.url,
             "title": e.source.title, "date": str(e.source.publication_date), "tasks": e.task_ids,
             "matched": e.matched_terms, "score": e.score, "status": e.status_by_task, "notes": e.notes}
            for e in state.evidence
        ],
        "rejected": [r.model_dump() for r in state.rejected],
        "rounds": rounds,
        "retry_fired": len(rounds) > 1,
        "errors": state.errors,
    }


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")


def main() -> None:
    load_dotenv(ROOT / ".env")
    resolver = EntityResolver()
    classifier = SourceClassifier(brands=resolver.seed.brands)
    as_of = date.today()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--label", required=True, help="subfolder of tests/fixtures/live_search/ to write to")
    parser.add_argument("queries", nargs="*", help=f"default: {QUERIES}")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9_]+", args.label):
        parser.error("--label: lowercase letters, digits and _ only")
    out_dir = FIXTURES_DIR / args.label
    summaries = [run(raw, as_of, resolver, classifier, out_dir) for raw in args.queries or QUERIES]
    print(json.dumps(summaries, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
