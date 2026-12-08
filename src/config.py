"""Environment-backed settings. No model names are hardcoded (D3)."""

import os
from typing import Literal

MODEL_ENV = {"fast": "MODEL_FAST", "smart": "MODEL_SMART"}


class ConfigError(RuntimeError):
    """A required setting is missing or invalid."""


def model_name(kind: Literal["fast", "smart"]) -> str:
    variable = MODEL_ENV[kind]
    value = os.environ.get(variable, "").strip()
    if not value:
        raise ConfigError(f"{variable} is not set (see .env.example)")
    return value


def llm_temperature() -> float | None:
    """Temperature for parsing/extraction (D3: low). Defaults to 0.

    Set LLM_TEMPERATURE to an empty value to omit the parameter, for models
    that do not accept one.
    """
    raw = os.environ.get("LLM_TEMPERATURE", "0").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"LLM_TEMPERATURE must be a number or empty, got {raw!r}") from exc


def _required(variable: str) -> str:
    value = os.environ.get(variable, "").strip()
    if not value:
        raise ConfigError(f"{variable} is not set (see .env.example)")
    return value


def openai_api_key() -> str:
    return _required("OPENAI_API_KEY")


def tavily_api_key() -> str:
    return _required("TAVILY_API_KEY")


def serper_api_key() -> str:
    return _required("SERPER_API_KEY")


def search_provider_name() -> str:
    """Which text search provider to use (D2). Only 'tavily' exists so far."""
    return os.environ.get("SEARCH_PROVIDER", "tavily").strip().lower() or "tavily"


CacheMode = Literal["read_write", "read_only", "off"]
CACHE_MODES: tuple[CacheMode, ...] = ("read_write", "read_only", "off")


def cache_mode() -> CacheMode:
    """D10. read_write: use + fill the cache; read_only: cache hits only, never
    call a live API (demo mode); off: always call live, store nothing."""
    raw = os.environ.get("CACHE_MODE", "read_write").strip().lower() or "read_write"
    if raw not in CACHE_MODES:
        raise ConfigError(f"CACHE_MODE must be one of {', '.join(CACHE_MODES)}, got {raw!r}")
    return raw  # type: ignore[return-value]
