"""Research planner (D7): deterministic search plan from the resolved query.

No LLM. Queries are built from fixed templates filled with what the parser and
the seed resolver produced (brand, designer, season, line, tenure spans), so the
same question always yields the same searches and nothing is invented.
"""

from src.agents.fashion_analyst import describe_target
from src.models.query import (
    Line,
    ResearchIntent,
    ResearchQuery,
    ResearchTarget,
    SeasonRef,
    SeasonType,
)
from src.models.research import (
    ImageChain,
    ImageStep,
    ResearchPlan,
    SearchTask,
    SiteSearch,
    TaskKind,
)
from src.resolvers.entity_resolver import EntityResolver, ResolutionResult
from src.utils.seasons import default_line, season_for_line, season_key

# Short labels follow runway-review naming ("Fall 2007 Ready-to-Wear"); long ones the press.
SHORT_SEASON = {
    SeasonType.SS: "Spring",
    SeasonType.FW: "Fall",
    SeasonType.PRE_FALL: "Pre-Fall",
    SeasonType.RESORT: "Resort",
    SeasonType.COUTURE_SS: "Spring Couture",
    SeasonType.COUTURE_FW: "Fall Couture",
}
LONG_SEASON = {
    SeasonType.SS: "Spring/Summer",
    SeasonType.FW: "Fall/Winter",
    SeasonType.PRE_FALL: "Pre-Fall",
    SeasonType.RESORT: "Resort",
    SeasonType.COUTURE_SS: "Spring/Summer Haute Couture",
    SeasonType.COUTURE_FW: "Fall/Winter Haute Couture",
}
LINE_LABEL = {Line.WOMENSWEAR_RTW: "Ready-to-Wear", Line.MENSWEAR: "Menswear"}
# Runway-database naming: "<runway name> Fall 2007 Ready-to-Wear", "... Spring 1999 Couture".
RUNWAY_SEASON = {
    SeasonType.SS: "Spring",
    SeasonType.FW: "Fall",
    SeasonType.PRE_FALL: "Pre-Fall",
    SeasonType.RESORT: "Resort",
    SeasonType.COUTURE_SS: "Spring",
    SeasonType.COUTURE_FW: "Fall",
}
RUNWAY_LINE = {Line.WOMENSWEAR_RTW: "Ready-to-Wear", Line.MENSWEAR: "Menswear", Line.COUTURE: "Couture"}

INTENT_KIND: dict[ResearchIntent, TaskKind] = {
    ResearchIntent.COLLECTION: "collection",
    ResearchIntent.PERSON_PROFILE: "person",
    ResearchIntent.BRAND_PERIOD: "brand_period",
    ResearchIntent.BRAND_DIRECTOR_ERA: "brand_director_era",
    ResearchIntent.BRAND_OVERVIEW: "brand",
}

MAX_SPANS = 3  # tenure spans searched individually in period/era tasks
REVIEWS = "runway collection review"  # searched on the tier-1/2 press (SearchTask.press_queries)
# Comparison (M6): axes are searched in groups, a few extra queries per side instead of one per axis.
AXES_PER_QUERY = 3
AXIS_WORDS = {  # brief §2.4 axes as search words; other axes are searched as written
    "creative direction": "creative direction",
    "design philosophy": "design philosophy",
    "silhouette": "silhouette",
    "color palette": "colour palette",
    "fabrics and textures": "fabrics",
    "craftsmanship": "craftsmanship",
    "inspirations and themes": "inspirations",
    "historical context": "history",
}


def plan_research(
    query: ResearchQuery, resolutions: list[ResolutionResult], resolver: EntityResolver
) -> ResearchPlan:
    planner = _Planner(query, resolutions, resolver)
    return planner.plan()


class _Planner:
    def __init__(self, query: ResearchQuery, resolutions: list[ResolutionResult], resolver: EntityResolver) -> None:
        self.query = query
        self.resolutions = resolutions
        self.resolver = resolver
        self.tasks: list[SearchTask] = []
        self.image_chains: list[ImageChain] = []
        self.notes: list[str] = []

    def plan(self) -> ResearchPlan:
        if self.query.intent == ResearchIntent.GENERAL_TOPIC:
            self._general_topic()
        for index, target in enumerate(self.query.targets):
            resolution = self.resolutions[index] if index < len(self.resolutions) else None
            kind = self._kind(target)
            if kind is None:
                self.notes.append(f"target {index + 1}: nothing to search (no brand, designer or season)")
                continue
            builder = getattr(self, f"_{kind}")
            builder(index, target, resolution)
            if self.query.intent == ResearchIntent.COMPARISON:
                self._add_axis_queries(self.tasks[-1], target, resolution)
            self.image_chains.append(self._image_chain(index, target, resolution, kind, self.tasks[-1]))
        return ResearchPlan(tasks=self.tasks, image_chains=self.image_chains, notes=self.notes)

    def _add_axis_queries(self, task: SearchTask, target: ResearchTarget, resolution: ResolutionResult | None) -> None:
        """Comparison: per side, the axes in groups of AXES_PER_QUERY, in the first round."""
        names = " and ".join(self._director_names(target, resolution)) if target.director else ""
        season = f"{SHORT_SEASON[target.season_type]} {target.season_year}" if target.season_type else ""
        subject = _join(names, target.brand or "", season) or _join(*self._director_names(target, resolution))
        words = [AXIS_WORDS.get(axis.casefold(), axis.casefold()) for axis in self.query.comparison_axes]
        groups = [words[i : i + AXES_PER_QUERY] for i in range(0, len(words), AXES_PER_QUERY)]
        task.query_rounds[0] = _unique([*task.query_rounds[0], *(_join(subject, *group) for group in groups)])

    # ------------------------------------------------------------- kinds

    def _kind(self, target: ResearchTarget) -> TaskKind | None:
        if self.query.intent in INTENT_KIND:
            kind = INTENT_KIND[self.query.intent]
            # A "collection" without any season or name has nothing to anchor on.
            if kind == "collection" and not (self._has_season(target) or target.collection_name):
                return self._infer_kind(target)
            return kind
        return self._infer_kind(target)  # comparison: each side decides for itself

    @staticmethod
    def _has_season(target: ResearchTarget) -> bool:
        return target.season_type is not None or bool(target.season_candidates)

    def _infer_kind(self, target: ResearchTarget) -> TaskKind | None:
        if self._has_season(target) or target.collection_name:
            return "collection"
        if target.brand and target.director:
            return "brand_director_era"
        if target.director:
            return "person"
        if target.brand and (target.year_from or target.year_to or target.season_year):
            return "brand_period"
        if target.brand:
            return "brand"
        return None

    def _add(
        self,
        index: int | None,
        kind: TaskKind,
        description: str,
        rounds: list[list[str]],
        required: list[list[str]],
        **checks,
    ) -> None:
        rounds = [_unique(r) for r in rounds if r]
        self.tasks.append(
            SearchTask(
                task_id=f"T{len(self.tasks) + 1}",
                target_index=index,
                kind=kind,
                description=description,
                query_rounds=rounds,
                required_terms=[group for group in required if group],
                **checks,
            )
        )

    # ---------------------------------------------------------- builders

    def _collection(self, index: int, target: ResearchTarget, resolution: ResolutionResult | None) -> None:
        brand = target.brand or ""
        directors = self._director_names(target, resolution)
        # Every name of an interim duo goes into the query, not just the first.
        names = " and ".join(directors)
        line_label = LINE_LABEL.get(target.line, "") if target.line else ""
        year = target.season_year

        seasons = [target.season_type] if target.season_type else list(target.season_candidates)
        line = target.line or (resolution.line if resolution else None)
        if line is None and len(seasons) == 1:
            line = default_line(seasons[0])
        # What the page must name: FW on the couture line is "Fall Couture" (COUTURE_FW).
        checked_seasons = _unique(season_for_line(season, line) or season for season in seasons) if line else seasons
        runway_name = self._runway_name(target)
        first: list[str] = []
        second: list[str] = []
        third: list[str] = []
        official: list[str] = []
        as_of = self.query.as_of_date
        for season in seasons:
            short, long = SHORT_SEASON[season], LONG_SEASON[season]
            if year and season_key(season, year) > as_of.year * 12 + as_of.month:
                # Not shown yet as of as_of_date (D1): there are no reviews, only announcements.
                first.append(_join(brand, short, year, "show announcement date location"))
            first.append(_join(brand, short, year, line_label, "review"))
            first.append(_join(names, brand, long, year, "collection"))
            runway_line = default_line(season) if season not in (SeasonType.SS, SeasonType.FW) else line
            runway_label = _join(RUNWAY_SEASON[season], year, RUNWAY_LINE.get(runway_line, ""))
            second.append(_join(runway_name, runway_label))
            official.append(_join(brand, runway_label, "show"))
            second.append(_join(brand, short, year, "runway show"))
            third.append(_join(brand, long, year, "fashion show", names))
        if target.collection_name:
            first.insert(0, _join(brand, target.collection_name, year))
            second.append(_join(brand, target.collection_name, "collection", names))

        label = " or ".join(f"{s.value} {year}" for s in seasons) if seasons else (target.collection_name or "")
        description = _join(brand or "(no brand)", label, f"({target.line.value})" if target.line else "")
        if directors:
            description += f" — {' & '.join(directors)}"
        required = [self._brand_terms(target, line) or self._director_terms(target, resolution)]
        if year:
            required.append([str(year)])
        self._add(
            index, "collection", description, [first, second, third], required,
            seasons=checked_seasons, season_year=year, line=line, excluded_terms=self._other_line_terms(target, line),
            site_searches=self._site_searches(target.brand, official),
        )

    def _person(self, index: int, target: ResearchTarget, resolution: ResolutionResult | None) -> None:
        name = target.director or ""
        brands = _unique(self.resolver.brands[span.brand_id].name for span in (resolution.tenures if resolution else []))
        # Design first (user, 2026-12-04): what the designer made and how it is read; the career
        # timeline comes from the seed. Biography is a retry, not the main search.
        first = [_join(name, "inspirations references art craft"), _join(name, "signature designs aesthetic"),
                 _join(name, "most iconic collections"),
                 *(_join(name, brand, "collections designs") for brand in brands)]
        second = [_join(name, "fashion critics review designer"), _join(name, "fashion designer biography")]
        third = [_join(name, "designer profile interview")]
        sites = [site for brand in brands for site in self._site_searches(brand, [_join(name, brand)])]
        self._add(index, "person", f"{name} — profile and career", [first, second, third],
                  [self._director_terms(target, resolution)], site_searches=sites,
                  press_queries=[_join(name, brand, REVIEWS) for brand in brands] or [_join(name, REVIEWS)])

    def _brand_period(self, index: int, target: ResearchTarget, resolution: ResolutionResult | None) -> None:
        brand = target.brand or ""
        low = target.year_from or target.season_year
        high = target.year_to or target.season_year
        label = _period_label(low, high)
        first = [_join(brand, label, "collections signature looks"), _join(brand, label, "design silhouettes")]
        first += [self._span_query(brand, span) for span in self._spans(resolution)]
        second = [_join(brand, "fashion house", label), _join(brand, "history", label, "creative director")]
        third = [_join(brand, label, "design archive")]
        self._add(
            index, "brand_period", _join(brand, label), [first, second, third], [self._brand_terms(target)],
            year_from=low, year_to=high, site_searches=self._site_searches(target.brand, [_join(brand, label)]),
            press_queries=_unique(_join(self._span_query(brand, span), REVIEWS) for span in self._spans(resolution))
            or [_join(brand, label, REVIEWS)],
        )

    def _brand_director_era(self, index: int, target: ResearchTarget, resolution: ResolutionResult | None) -> None:
        brand = target.brand or ""
        directors = self._director_names(target, resolution)
        name = " & ".join(directors) or (target.director or "")
        spans = self._spans(resolution)
        years = _period_label(spans[0].year_from, spans[-1].year_to) if spans else ""
        first = [_join(name, "at", brand), _join(name, brand, "collections", years),
                 _join(name, brand, "signature looks design language"), _join(name, brand, "inspirations references art")]
        second = [_join(name, brand, "legacy review critics")]
        third = [_join(name, brand, "creative director appointment")]
        self._add(index, "brand_director_era", _join(brand, "under", name, years), [first, second, third],
                  [self._brand_terms(target), self._director_terms(target, resolution)],
                  site_searches=self._site_searches(target.brand, [_join(name, brand)]),
                  press_queries=[_join(name, brand, REVIEWS)])

    def _brand(self, index: int, target: ResearchTarget, resolution: ResolutionResult | None) -> None:
        brand = target.brand or ""
        first = [_join(brand, "house codes signature style iconic designs"), _join(brand, "fashion house history")]
        second = [_join(brand, "creative directors history"), _join(brand, "fashion critics")]
        third = [_join(brand, "current creative director")]
        self._add(index, "brand", f"{brand} — house overview", [first, second, third], [self._brand_terms(target)],
                  site_searches=self._site_searches(target.brand, [_join(brand, "history")]))

    def _general_topic(self) -> None:
        topic = self.query.topic or self.query.raw_query
        context = self.query.season_context
        season = _season_label(context) if context else ""
        year = context.year if context else self.query.as_of_date.year
        first = [_join(topic, season), _join(topic, year)] if season else [_join(topic, year)]
        second = [_join(topic, "runway analysis", season or year)]
        third = [_join(topic, "industry report", year)]
        self._add(None, "general_topic", _join(topic, f"({season})" if season else ""), [first, second, third], [])
        subject = _join(topic, season)
        self.image_chains.append(ImageChain(target_index=None, label=subject, steps=[ImageStep(
            level=0, subject=subject, query=_join(topic, season or year, "runway"),
            year_from=context.year if context else None, year_to=context.year if context else None,
        )]))

    # ------------------------------------------------------------ images (M7)

    def _image_chain(
        self, index: int, target: ResearchTarget, resolution: ResolutionResult | None, kind: TaskKind, task: SearchTask
    ) -> ImageChain:
        """The target first, then the next most relevant keys (user-agreed order, M7):
        collection -> its designers -> house; era -> designer -> house; period -> its designers
        -> house; person -> portrait -> houses they led; house -> house -> current creative director."""
        brand = self.resolver.find_brand(target.brand) if target.brand else None
        house = brand.name if brand else (target.brand or "")
        names = self._director_names(target, resolution)
        steps: list[ImageStep] = []

        if kind == "collection":
            runway = self._runway_name(target)
            for season in task.seasons:
                label = _join(RUNWAY_SEASON[season], task.season_year,
                              RUNWAY_LINE.get(task.line if season in (SeasonType.SS, SeasonType.FW)
                                              else default_line(season), ""))
                steps.append(ImageStep(
                    level=0, subject=describe_target(target), query=_join(runway, label, "runway look"),
                    required_terms=task.required_terms[:1], seasons=[season], season_year=task.season_year,
                    line=task.line, excluded_terms=task.excluded_terms,
                ))
            if names:
                steps.append(self._designer_step(1, names, self._terms_for(names),
                                                 f"Not from this collection: {' & '.join(names)}, its designer(s) of record."))
            steps.append(self._house_step(2, target, f"Not from this collection: an image of {house}."))
        elif kind == "brand_director_era":
            # Identity: the designer. Design: their runway at the house (plus collections the sources name).
            who = " & ".join(names)
            steps.append(self._identity(self._designer_step(0, names, self._terms_for(names), None)))
            steps.append(self._identity(self._house_step(1, target, None)))
            steps.append(ImageStep(level=0, subject=f"{who} at {house}", query=_join(" ".join(names), house, "runway"),
                                   required_terms=task.required_terms))
        elif kind == "brand_period":
            # Identity: the house. Design: its runway in the period.
            period = _period_label(task.year_from, task.year_to)
            steps.append(self._identity(self._house_step(0, target, None)))
            steps.append(ImageStep(level=0, subject=f"{house} {period}", query=_join(house, period, "runway"),
                                   required_terms=task.required_terms, year_from=task.year_from, year_to=task.year_to))
        elif kind == "person":
            # Identity: a portrait, else a house they led. Design: their runway work.
            name = target.director or " & ".join(names)
            terms = task.required_terms[0] if task.required_terms else [name]
            steps.append(self._identity(self._designer_step(0, [name], terms, None)))
            houses = _unique(self.resolver.brands[span.brand_id] for span in (resolution.tenures if resolution else []))
            for level, career_house in enumerate(houses[:2], start=1):
                steps.append(ImageStep(
                    role="identity", level=level, subject=career_house.name,
                    query=_join(career_house.name, "fashion house"), required_terms=[_unique(career_house.all_names())],
                ))
            steps.append(ImageStep(level=0, subject=f"{name} runway", query=_join(name, "runway collection look"),
                                   required_terms=[terms]))
        else:  # brand
            # Identity: the house. Design: its signature designs on the runway.
            steps.append(self._identity(self._house_step(0, target, None)))
            steps.append(ImageStep(level=0, subject=f"{house} runway", query=_join(house, "iconic designs runway"),
                                   required_terms=[self._brand_terms(target)]))
        return ImageChain(target_index=index, label=describe_target(target), steps=steps)

    @staticmethod
    def _identity(step: ImageStep) -> ImageStep:
        return step.model_copy(update={"role": "identity", "fallback_note": None})

    def _designer_step(self, level: int, names: list[str], terms: list[str], note: str | None) -> ImageStep:
        who = " & ".join(names)
        return ImageStep(level=level, subject=who, query=_join(" ".join(names), "fashion designer"),
                         required_terms=[terms] if terms else [], fallback_note=note)

    def _house_step(self, level: int, target: ResearchTarget, note: str | None) -> ImageStep:
        brand = self.resolver.find_brand(target.brand) if target.brand else None
        house = brand.name if brand else (target.brand or "")
        return ImageStep(level=level, subject=house, query=_join(house, "fashion house"),
                         required_terms=[self._brand_terms(target)], fallback_note=note)

    def _terms_for(self, names: list[str]) -> list[str]:
        terms: list[str] = []
        for name in names:
            director = self.resolver.find_director(name)
            terms += [director.name, *director.aliases] if director else [name]
        return _unique(terms)

    # ----------------------------------------------------------- helpers

    def _director_names(self, target: ResearchTarget, resolution: ResolutionResult | None) -> list[str]:
        ids = target.resolved_director_ids or (resolution.resolved_director_ids if resolution else [])
        names = [self.resolver.directors[i].name for i in ids if i in self.resolver.directors]
        if not names and target.director:
            names = [target.director]
        return names

    def _brand_terms(self, target: ResearchTarget, line: Line | None = None) -> list[str]:
        """Names a page may use for the brand; line aliases only for their own lines."""
        if not target.brand:
            return []
        brand = self.resolver.find_brand(target.brand)
        return _unique(brand.names_for_line(line)) if brand else [target.brand]

    def _other_line_terms(self, target: ResearchTarget, line: Line | None) -> dict[str, str]:
        brand = self.resolver.find_brand(target.brand) if target.brand else None
        if brand is None:
            return {}
        return {name: ", ".join(item.value for item in lines) for name, lines in brand.other_line_names(line).items()}

    def _site_searches(self, brand_name: str | None, queries: list[str]) -> list[SiteSearch]:
        """Queries on the house's official domains (seed), looked up first for facts (D8).
        None for houses outside the seed or without official domains."""
        brand = self.resolver.find_brand(brand_name) if brand_name else None
        if brand is None or not brand.official_domains:
            return []
        return [SiteSearch(query=query, domains=list(brand.official_domains)) for query in _unique(queries) if query]

    def _runway_name(self, target: ResearchTarget) -> str:
        brand = self.resolver.find_brand(target.brand) if target.brand else None
        if brand is None:
            return target.brand or ""
        return brand.runway_name or brand.name

    def _director_terms(self, target: ResearchTarget, resolution: ResolutionResult | None) -> list[str]:
        terms: list[str] = []
        ids = target.resolved_director_ids or (resolution.resolved_director_ids if resolution else [])
        if target.director:
            match = self.resolver.find_director(target.director)
            ids = [match.director_id] if match else ids
            if not match:
                terms.append(target.director)
        for director_id in ids:
            director = self.resolver.directors.get(director_id)
            if director:
                terms += [director.name, *director.aliases]
        return _unique(terms)

    @staticmethod
    def _spans(resolution: ResolutionResult | None) -> list:
        return list(resolution.tenures[:MAX_SPANS]) if resolution else []

    @staticmethod
    def _span_query(brand: str, span) -> str:
        return _join(" & ".join(span.director_names), brand, _period_label(span.year_from, span.year_to))


def _season_label(ref: SeasonRef) -> str:
    return f"{SHORT_SEASON[ref.season_type]} {ref.year}"


def _period_label(low: int | None, high: int | None) -> str:
    if low and high and low == high:
        return str(low)
    if low and high and low % 10 == 0 and high == low + 9:
        return f"{low}s"
    if low and high:
        return f"{low}-{high}"
    if low:
        return f"{low}-present"
    if high:
        return f"until {high}"
    return ""


def _join(*parts) -> str:
    return " ".join(str(part).strip() for part in parts if part not in (None, "") and str(part).strip())


def _unique(values) -> list:
    seen: list = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return seen
