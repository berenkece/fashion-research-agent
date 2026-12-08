"""image_research (M7): run each target's image chain and verify results (D9).

Person, house, era and period reports (user, 2026-12-04): first one identity image
(the person or the house), then design images: the collections the report's sources
name most, each searched by house + season, then the runway as a fallback.

Per target, steps run in order (the target itself, then fallback keys agreed with
the user) and stop at the first step with a verified image, so a fallback costs a
search only when it is needed. An image is verified (D9) only if its source page
- is tier 1/2 (forums, social media and other blocked platforms are dropped outright), and
- names, in its title or URL, every required term group (brand, designer) and, when the
  step has one, the target season/year/line or a year/decade in the period.
Only URLs are kept; nothing is downloaded.
"""

from collections import Counter

from src.agents.fashion_analyst import SEASON_LABEL, describe_target
from src.agents.research_planner import RUNWAY_LINE, RUNWAY_SEASON
from src.agents.validator import identity_text, mentions_any, season_verdict
from src.models.analysis import AnalysisResult
from src.models.collection import ImageReference
from src.models.query import ResearchQuery
from src.models.research import ImageChain, ImageStep, ResearchPlan
from src.resolvers.entity_resolver import EntityResolver
from src.tools.image_search import ImageResult, ImageSearchProvider
from src.utils.seasons import default_line, find_season_mentions, mentions_period
from src.utils.source_utils import SourceClassifier

MAX_IMAGES = 6  # verified images per report
RESULTS_PER_QUERY = 10
MAX_UNVERIFIED_PER_TARGET = 3  # kept for the record (UI may show them collapsed), never in the PDF/report body
MAX_COLLECTIONS = 3  # named collections searched per target, most mentioned first
PER_COLLECTION = 2  # design images per named collection


def collection_steps(
    analysis: AnalysisResult | None, query: ResearchQuery, resolver: EntityResolver
) -> dict[int, list[ImageStep]]:
    """Design image searches for the collections the report's sources name, per target:
    {target index: steps}, most mentioned first. Each is verified like a collection image (D9):
    the page must name the house and that season and year."""
    if analysis is None or not query.targets:
        return {}
    labels = [describe_target(t) for t in query.targets]
    found: dict[int, dict[tuple, ImageStep]] = {}
    counts: Counter = Counter()
    for item in analysis.claims:
        if item.claim.origin != "web" or not item.collection_season:
            continue
        index = labels.index(item.group) if item.group in labels else 0
        house_text = item.collection_house or query.targets[index].brand
        mentions = find_season_mentions(item.collection_season, reference_year=query.as_of_date.year)
        if not house_text or not mentions:
            continue
        mention = mentions[0]
        brand = resolver.find_brand(house_text)
        house = brand.name if brand else house_text
        runway = (brand.runway_name or brand.name) if brand else house_text
        terms = list(dict.fromkeys(brand.names_for_line(mention.line))) if brand else [house_text]
        key = (house.casefold(), tuple(mention.candidates), mention.year)
        counts[(index, key)] += 1
        if key in found.setdefault(index, {}):
            continue
        season = mention.candidates[0]
        line = mention.line or default_line(season)
        runway_label = " ".join(part for part in (RUNWAY_SEASON[season], str(mention.year),
                                                  RUNWAY_LINE.get(line, "")) if part)
        found[index][key] = ImageStep(
            role="design", level=0, subject=f"{house} {SEASON_LABEL[season]} {mention.year}",
            query=f"{runway} {runway_label} runway look", required_terms=[terms],
            seasons=list(mention.candidates), season_year=mention.year, line=mention.line,
        )
    return {
        index: [step for key, step in sorted(steps.items(), key=lambda kv: -counts[(index, kv[0])])][:MAX_COLLECTIONS]
        for index, steps in found.items()
    }


def run_image_research(
    plan: ResearchPlan | None, provider: ImageSearchProvider, classifier: SourceClassifier,
    design_steps: dict[int, list[ImageStep]] | None = None,
) -> tuple[list[ImageReference], list[str], list[str]]:
    """(images, gaps, errors). Verified images first, at least one per target when found."""
    chains = plan.image_chains if plan else []
    per_target = max(1, MAX_IMAGES // max(1, len(chains)))
    images: list[ImageReference] = []
    gaps: list[str] = []
    errors: list[str] = []
    seen: set[str] = set()
    for chain in chains:
        if any(step.role == "identity" for step in chain.steps):
            named = (design_steps or {}).get(chain.target_index, [])
            verified, unverified, chain_errors = _identity_then_designs(
                chain, named, provider, classifier, seen, max(2, per_target))
        else:
            verified, unverified, chain_errors = _run_chain(chain, provider, classifier, seen, per_target)
        errors += chain_errors
        if not verified:
            gaps.append(f"No verified image found for {chain.label} (D9), including fallbacks.")
        images += verified + unverified
    for number, image in enumerate(images, start=1):
        image.image_id = f"I{number}"
    return images, gaps, errors


def _run_chain(
    chain: ImageChain, provider: ImageSearchProvider, classifier: SourceClassifier, seen: set[str], limit: int
) -> tuple[list[ImageReference], list[ImageReference], list[str]]:
    verified: list[ImageReference] = []
    unverified: list[ImageReference] = []
    errors: list[str] = []
    for step in chain.steps:
        try:
            results = provider.search(step.query, RESULTS_PER_QUERY)
        except Exception as exc:  # noqa: BLE001 - one failed search must not stop the chain
            errors.append(f"image_research: '{step.query}': {exc}")
            continue
        for result in results:
            key = result.image_url.strip()
            if key in seen:
                continue
            status, reason, publisher, tier = verify_image(result, step, classifier)
            if status == "blocked":
                continue
            reference = _reference(result, step, chain, status, reason, publisher, tier)
            if status == "verified" and len(verified) < limit:
                verified.append(reference)
                seen.add(key)
            elif status == "unverified" and step.level == 0 and len(unverified) < MAX_UNVERIFIED_PER_TARGET:
                unverified.append(reference)
                seen.add(key)
        if verified:
            break  # fallbacks only when the more relevant key found nothing
    return verified, unverified, errors


def _identity_then_designs(
    chain: ImageChain, named: list[ImageStep], provider: ImageSearchProvider, classifier: SourceClassifier,
    seen: set[str], limit: int,
) -> tuple[list[ImageReference], list[ImageReference], list[str]]:
    """One identity image (first identity step that finds one), then up to limit - 1 design
    images: the named collections (PER_COLLECTION each), then the runway fallback."""
    errors: list[str] = []
    unverified: list[ImageReference] = []
    identity: list[ImageReference] = []
    for step in (s for s in chain.steps if s.role == "identity"):
        identity += _search(step, chain, provider, classifier, seen, 1, unverified, errors)
        if identity:
            break
    designs: list[ImageReference] = []
    for step in [*named, *(s for s in chain.steps if s.role == "design")]:
        room = limit - len(identity) - len(designs)
        if room <= 0:
            break
        cap = PER_COLLECTION if step in named else room
        designs += _search(step, chain, provider, classifier, seen, min(cap, room), unverified, errors)
    return identity + designs, unverified[:MAX_UNVERIFIED_PER_TARGET], errors


def _search(step: ImageStep, chain: ImageChain, provider: ImageSearchProvider, classifier: SourceClassifier,
            seen: set[str], limit: int, unverified: list[ImageReference], errors: list[str]) -> list[ImageReference]:
    try:
        results = provider.search(step.query, RESULTS_PER_QUERY)
    except Exception as exc:  # noqa: BLE001 - one failed search must not stop the others
        errors.append(f"image_research: '{step.query}': {exc}")
        return []
    verified: list[ImageReference] = []
    for result in results:
        key = result.image_url.strip()
        if key in seen:
            continue
        status, reason, publisher, tier = verify_image(result, step, classifier)
        if status == "blocked":
            continue
        reference = _reference(result, step, chain, status, reason, publisher, tier)
        if status == "verified" and len(verified) < limit:
            verified.append(reference)
            seen.add(key)
        elif status == "unverified" and step.role == "design" and len(unverified) < MAX_UNVERIFIED_PER_TARGET:
            unverified.append(reference)
            seen.add(key)
    return verified


def verify_image(
    result: ImageResult, step: ImageStep, classifier: SourceClassifier
) -> tuple[str, str, str, int | None]:
    """(status, reason, publisher, tier): status is verified, unverified or blocked."""
    found = classifier.classify(result.source_url)
    if found.blocked_reason:
        return "blocked", found.blocked_reason, found.publisher, None
    text = identity_text(result.source_url, result.title)
    for term, lines in step.excluded_terms.items():
        if mentions_any(text, [term]):
            return "unverified", f"source page is about {term} ({lines})", found.publisher, found.tier
    if found.tier is None or found.tier > 2:
        return "unverified", f"source page is tier {found.tier} ({found.publisher})", found.publisher, found.tier
    for group in step.required_terms:
        if group and not mentions_any(text, group):
            return "unverified", f"source page does not name {group[0]}", found.publisher, found.tier
    if step.seasons and step.season_year:
        verdict, _ = season_verdict(step.seasons, step.season_year, step.line,
                                    find_season_mentions(text, reference_year=step.season_year))
        if verdict != "match":
            label = f"{'/'.join(s.value for s in step.seasons)} {step.season_year}"
            return "unverified", f"source page does not name {label}", found.publisher, found.tier
    if (step.year_from or step.year_to) and not mentions_period(text, step.year_from, step.year_to):
        return "unverified", "source page names no year in the period", found.publisher, found.tier
    return "verified", f"tier-{found.tier} page ({found.publisher}) names {step.subject}", found.publisher, found.tier


def _reference(result: ImageResult, step: ImageStep, chain: ImageChain, status: str, reason: str,
               publisher: str, tier: int | None) -> ImageReference:
    title = result.title.strip()
    caption = step.subject if not title else f"{step.subject} — {title[:120]}"
    return ImageReference(
        image_id="", image_url=result.image_url, source_url=result.source_url, caption=caption,
        verification_status=status, verification_reason=reason, subject=step.subject, target=chain.label,
        fallback_note=step.fallback_note, source_title=title, source_publisher=publisher, source_tier=tier,
    )
