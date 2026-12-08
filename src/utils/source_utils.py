"""Source classification (D8): tier by domain, blocked forums/social media, URL keys.

Pure and deterministic. Tier data comes from `config/source_tiers.yaml`; houses'
official domains come from the seed (`Brand.official_domains`).
"""

from functools import cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field

from src.models.collection import Brand

TIERS_PATH = Path(__file__).resolve().parents[2] / "config" / "source_tiers.yaml"

SourceType = Literal["official", "museum", "press", "web"]


class TierEntry(BaseModel):
    publisher: str
    type: SourceType = "press"
    domains: list[str] = Field(min_length=1)


class BlockRules(BaseModel):
    platforms: list[str] = Field(default_factory=list)  # registrable-domain labels: "pinterest"
    domains: list[str] = Field(default_factory=list)  # exact domains (and their subdomains)
    host_prefixes: list[str] = Field(default_factory=list)
    path_markers: list[str] = Field(default_factory=list)
    search_exclude_domains: list[str] = Field(default_factory=list)  # passed to the search provider


class SourceTierConfig(BaseModel):
    tier_1: list[TierEntry] = Field(default_factory=list)
    tier_2: list[TierEntry] = Field(default_factory=list)
    blocked: BlockRules = Field(default_factory=BlockRules)


class SourceClass(BaseModel):
    """How one URL is treated as evidence."""

    domain: str
    tier: int | None  # None when blocked
    publisher: str
    source_type: SourceType
    blocked_reason: str | None = None


def load_tier_config(path: Path = TIERS_PATH) -> SourceTierConfig:
    return SourceTierConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


@cache
def default_tier_config() -> SourceTierConfig:
    return load_tier_config()


def host_of(url: str) -> str:
    host = (urlsplit(url.strip()).hostname or "").lower().rstrip(".")
    return host.removeprefix("www.")


# Second-level labels used under country codes (pinterest.co.uk, pinterest.com.au).
# A heuristic instead of the full Public Suffix List, which would need a download.
_SECOND_LEVEL = {"co", "com", "net", "org", "gov", "edu", "ac", "ne", "or", "gob", "gv"}


def registrable_label(host: str) -> str:
    """The name right before the public suffix: "uk.pinterest.co.uk" -> "pinterest",
    "pinterest.ca" -> "pinterest", "youtu.be" -> "youtu"."""
    labels = [label for label in host.lower().rstrip(".").split(".") if label]
    if len(labels) < 2:
        return labels[0] if labels else ""
    suffix = 1
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        suffix = 2
    return labels[-suffix - 1]


def _matches(host: str, domain: str) -> bool:
    domain = domain.lower().removeprefix("www.")
    return host == domain or host.endswith("." + domain)


def url_key(url: str) -> str:
    """Identity of a page for de-duplication: host + path, no scheme/www/query/fragment."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") or "/"
    return f"{host_of(url)}{path}".lower()


class SourceClassifier:
    def __init__(self, config: SourceTierConfig | None = None, brands: list[Brand] | None = None) -> None:
        self.config = config if config is not None else default_tier_config()
        self.official = [(domain, brand.name) for brand in brands or [] for domain in brand.official_domains]

    def classify(self, url: str) -> SourceClass:
        host = host_of(url)
        if not host:
            return SourceClass(domain="", tier=None, publisher="", source_type="web", blocked_reason="not a web URL")

        reason = self._blocked(host, urlsplit(url).path.lower())
        if reason:
            return SourceClass(domain=host, tier=None, publisher=host, source_type="web", blocked_reason=reason)

        for domain, brand_name in self.official:
            if _matches(host, domain):
                return SourceClass(domain=host, tier=1, publisher=brand_name, source_type="official")
        for tier, entries in ((1, self.config.tier_1), (2, self.config.tier_2)):
            for entry in entries:
                if any(_matches(host, domain) for domain in entry.domains):
                    return SourceClass(domain=host, tier=tier, publisher=entry.publisher, source_type=entry.type)
        return SourceClass(domain=host, tier=3, publisher=host, source_type="web")

    def strong_domains(self) -> list[str]:
        """Every tier-1/2 domain (config tiers + houses' official sites), for
        restricting retry searches to sources that can verify a fact."""
        domains = [domain for _, domain_list in self._tiered() for domain in domain_list]
        return _unique([*(domain for domain, _ in self.official), *domains])

    def press_domains(self) -> list[str]:
        """Tier-1/2 press: where runway reviews are published."""
        return _unique(domain for entry, domains in self._tiered() if entry.type == "press" for domain in domains)

    def search_exclude_domains(self) -> list[str]:
        return list(self.config.blocked.search_exclude_domains)

    def _tiered(self):
        for entry in [*self.config.tier_1, *self.config.tier_2]:
            yield entry, entry.domains

    def _blocked(self, host: str, path: str) -> str | None:
        rules = self.config.blocked
        if registrable_label(host) in {platform.lower() for platform in rules.platforms}:
            return f"blocked source (forum/social media): {host}"
        if any(_matches(host, domain) for domain in rules.domains):
            return f"blocked source (forum/social media): {host}"
        if any(host.startswith(prefix) for prefix in rules.host_prefixes):
            return f"blocked source (forum section): {host}"
        if any(marker in path + "/" for marker in rules.path_markers):
            return f"blocked source (forum page): {host}{path}"
        return None


def _unique(values) -> list:
    seen: list = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen
