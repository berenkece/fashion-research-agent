"""web_research (D7): run the planned searches through a SearchProvider.

Targets and tasks are searched sequentially (no fan-out in the MVP). A failing
query is recorded in `errors` and the rest still run.
"""

from src.models.research import ResearchPlan, RetrievedResult
from src.tools.web_search import SearchProvider

MAX_RESULTS = 5


def run_searches(
    plan: ResearchPlan,
    provider: SearchProvider,
    round_index: int,
    task_ids: list[str] | None = None,
    max_results: int = MAX_RESULTS,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    press_domains: list[str] | None = None,
) -> tuple[list[RetrievedResult], list[str]]:
    """Run round `round_index` of every selected task. Returns (results, errors).
    The domain filters go to the provider unchanged (see SearchProvider); the
    first round also runs each task's site searches with their own domains, and its
    press queries on `press_domains`."""
    results: list[RetrievedResult] = []
    errors: list[str] = []
    for task in plan.tasks:
        if task_ids is not None and task.task_id not in task_ids:
            continue
        if round_index >= len(task.query_rounds):
            continue
        searches = [(query, include_domains) for query in task.query_rounds[round_index]]
        if round_index == 0:
            # Official house sites first (D8): each site search keeps its own domain list.
            searches += [(site.query, site.domains) for site in task.site_searches]
            if press_domains:
                searches += [(query, press_domains) for query in task.press_queries]
        for query, domains in searches:
            try:
                found = provider.search(query, max_results, domains, exclude_domains)
            except Exception as exc:  # noqa: BLE001 - one bad query must not stop the rest
                errors.append(f"web_research: {task.task_id} '{query}': {exc}")
                continue
            results += [RetrievedResult(task_id=task.task_id, query=query, round=round_index, result=r) for r in found]
    return results, errors
