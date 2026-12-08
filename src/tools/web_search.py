"""Text search (D2). Workflow code depends only on `SearchProvider`.

Vendor adapters live here and are picked from env (`SEARCH_PROVIDER`), so a
provider can be swapped without touching the workflow.
"""

from datetime import date, datetime
from typing import Any, Protocol

from pydantic import BaseModel

from src.config import ConfigError, search_provider_name, tavily_api_key


class SearchResult(BaseModel):
    title: str
    url: str
    content: str = ""  # extracted page text or snippet
    published_date: date | None = None
    score: float | None = None  # provider relevance score, if any
    provider: str = ""


class SearchError(RuntimeError):
    """A search call failed (network, auth, quota, bad response)."""


class SearchProvider(Protocol):
    """`include_domains`: only these sites (empty = whole web). `exclude_domains`: never these."""

    name: str

    def search(
        self,
        query: str,
        max_results: int = 5,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
    ) -> list[SearchResult]: ...


# --------------------------------------------------------------------- Tavily

TAVILY_URL = "https://api.tavily.com/search"


class TavilySearchProvider:
    """Tavily REST API: POST /search with a Bearer key. Returns page content."""

    name = "tavily"

    def __init__(self, api_key: str | None = None, client: Any | None = None, timeout: float = 30.0) -> None:
        self._api_key = api_key
        self._client = client
        self._timeout = timeout

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx2

            self._client = httpx2.Client(timeout=self._timeout)
        return self._client

    def search(
        self,
        query: str,
        max_results: int = 5,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
    ) -> list[SearchResult]:
        import httpx2

        api_key = self._api_key or tavily_api_key()
        body: dict[str, Any] = {"query": query, "max_results": max_results, "search_depth": "basic"}
        if include_domains:
            body["include_domains"] = list(include_domains)
        if exclude_domains:
            body["exclude_domains"] = list(exclude_domains)
        try:
            response = self._get_client().post(
                TAVILY_URL, json=body, headers={"Authorization": f"Bearer {api_key}"}
            )
            response.raise_for_status()
            payload = response.json()
        except httpx2.HTTPStatusError as exc:
            raise SearchError(f"tavily: HTTP {exc.response.status_code}") from exc
        except (httpx2.HTTPError, ValueError) as exc:
            raise SearchError(f"tavily: {type(exc).__name__}: {exc}") from exc

        results = []
        for item in payload.get("results") or []:
            url = (item.get("url") or "").strip()
            if not url:
                continue
            results.append(
                SearchResult(
                    title=(item.get("title") or "").strip() or url,
                    url=url,
                    content=(item.get("content") or "").strip(),
                    published_date=_parse_date(item.get("published_date")),
                    score=item.get("score"),
                    provider=self.name,
                )
            )
        return results


def _parse_date(value: Any) -> date | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    for parser in (lambda v: datetime.fromisoformat(v).date(),
                   lambda v: datetime.strptime(v, "%a, %d %b %Y %H:%M:%S %Z").date()):
        try:
            return parser(text)
        except ValueError:
            continue
    return None


# -------------------------------------------------------------------- factory

def make_search_provider() -> SearchProvider:
    """The configured provider. Raises ConfigError if it is unknown or has no key."""
    name = search_provider_name()
    if name == "tavily":
        return TavilySearchProvider(api_key=tavily_api_key())
    raise ConfigError(f"SEARCH_PROVIDER {name!r} is not supported (available: tavily)")
