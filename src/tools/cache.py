"""SQLite cache for search and LLM calls (D10), keyed by a hash of the request.

Modes (`CACHE_MODE`):
- read_write: return hits, call live on a miss and store the answer.
- read_only:  return hits only; a miss is an error and nothing live is called
              (the demo runs this way on a pre-warmed cache).
- off:        always call live, store nothing.

`data/cache.sqlite` is gitignored; never commit it.
"""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, TypeAdapter

from src.config import CACHE_MODES, CacheMode, ConfigError
from src.llm.client import LLMError, StructuredLLM
from src.tools.image_search import ImageResult, ImageSearchError, ImageSearchProvider
from src.tools.web_search import SearchError, SearchProvider, SearchResult

CACHE_PATH = Path(__file__).resolve().parents[2] / "data" / "cache.sqlite"

T = TypeVar("T", bound=BaseModel)
_RESULTS = TypeAdapter(list[SearchResult])
_IMAGES = TypeAdapter(list[ImageResult])


class CacheMiss(LookupError):
    """read_only mode and the request is not cached."""


def request_key(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Cache:
    def __init__(self, path: Path = CACHE_PATH, mode: CacheMode = "read_write") -> None:
        if mode not in CACHE_MODES:
            raise ConfigError(f"unknown cache mode {mode!r}")
        self.path = path
        self.mode = mode
        self._conn: sqlite3.Connection | None = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self.path)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS cache ("
                " namespace TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,"
                " created_at TEXT NOT NULL, PRIMARY KEY (namespace, key))"
            )
        return self._conn

    def get(self, namespace: str, key: str) -> str | None:
        if self.mode == "off":
            return None
        row = self._db().execute(
            "SELECT value FROM cache WHERE namespace = ? AND key = ?", (namespace, key)
        ).fetchone()
        return row[0] if row else None

    def set(self, namespace: str, key: str, value: str) -> None:
        if self.mode != "read_write":
            return
        with self._db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO cache (namespace, key, value, created_at) VALUES (?, ?, ?, ?)",
                (namespace, key, value, datetime.now(UTC).isoformat()),
            )

    def lookup(self, namespace: str, payload: dict[str, Any]) -> tuple[str, str | None]:
        """(key, cached value or None). Raises CacheMiss in read_only mode."""
        key = request_key(payload)
        value = self.get(namespace, key)
        if value is None and self.mode == "read_only":
            raise CacheMiss(f"{namespace}: not in cache (CACHE_MODE=read_only)")
        return key, value

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


class CachedSearchProvider:
    """Wraps any SearchProvider. `inner` may be None in read_only mode (no key needed)."""

    def __init__(self, inner: SearchProvider | None, cache: Cache, name: str) -> None:
        self.inner = inner
        self.cache = cache
        self.name = name

    def search(
        self,
        query: str,
        max_results: int = 5,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
    ) -> list[SearchResult]:
        payload = {
            "provider": self.name,
            "query": query,
            "max_results": max_results,
            "include_domains": sorted(include_domains or []),
            "exclude_domains": sorted(exclude_domains or []),
        }
        try:
            key, cached = self.cache.lookup("search", payload)
        except CacheMiss as exc:
            raise SearchError(str(exc)) from exc
        if cached is not None:
            return _RESULTS.validate_json(cached)
        if self.inner is None:
            raise SearchError(f"{self.name}: search provider not configured")
        results = self.inner.search(query, max_results, include_domains, exclude_domains)
        self.cache.set("search", key, _RESULTS.dump_json(results).decode())
        return results


class CachedImageProvider:
    """Wraps any ImageSearchProvider. `inner` may be None in read_only mode (no key needed)."""

    def __init__(self, inner: ImageSearchProvider | None, cache: Cache, name: str) -> None:
        self.inner = inner
        self.cache = cache
        self.name = name

    def search(self, query: str, max_results: int = 10) -> list[ImageResult]:
        payload = {"provider": self.name, "query": query, "max_results": max_results}
        try:
            key, cached = self.cache.lookup("images", payload)
        except CacheMiss as exc:
            raise ImageSearchError(str(exc)) from exc
        if cached is not None:
            return _IMAGES.validate_json(cached)
        if self.inner is None:
            raise ImageSearchError(f"{self.name}: image search provider not configured")
        results = self.inner.search(query, max_results)
        self.cache.set("images", key, _IMAGES.dump_json(results).decode())
        return results


class CachedStructuredLLM:
    """Wraps a StructuredLLM; the key covers model, prompt, input, schema and temperature."""

    def __init__(self, inner: StructuredLLM, cache: Cache) -> None:
        self.inner = inner
        self.cache = cache

    def parse(
        self,
        *,
        model: str,
        instructions: str,
        user_input: str,
        schema: type[T],
        temperature: float | None,
    ) -> T:
        payload = {
            "model": model,
            "instructions": instructions,
            "input": user_input,
            "schema": schema.model_json_schema(),
            "temperature": temperature,
        }
        try:
            key, cached = self.cache.lookup("llm", payload)
        except CacheMiss as exc:
            raise LLMError(str(exc)) from exc
        if cached is not None:
            return schema.model_validate_json(cached)
        parsed = self.inner.parse(
            model=model, instructions=instructions, user_input=user_input, schema=schema, temperature=temperature
        )
        self.cache.set("llm", key, parsed.model_dump_json())
        return parsed
