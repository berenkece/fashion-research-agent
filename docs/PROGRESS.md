# Progress

## Status
| Milestone | Status | Notes |
|---|---|---|
| M0 Setup | completed | uv project initialized with Python 3.12 tooling |
| M1 Models + query schema | completed | Re-checked 2026-11-30: season normalizer bugs fixed, model invariants added, 71 tests |
| M2 Seed + resolver | completed | Seed re-verified, resolver rewritten, 40 tests |
| M3 Query parser | completed | LLM extraction + normalizer + resolver, mocked tests, live_eval.py |
| M4 Search + cache + graph skeleton | completed | Tavily adapter, SQLite cache, deterministic planner + validator, graph through evidence_validator, CLI; search layer run live 2026-12-02 |
| M4.1 Search-quality fixes | completed | Season/line/period checks, pattern blocklist, domain-filtered retries; live fixtures as regression tests; DECISIONS v5 applied (official sites, D11 note); 300 tests |
| M5 Analysis + report | completed | Claim extraction + checks, AI interpretation, deterministic report for all intents; 339 tests; not run against OpenAI yet |
| M6 Comparison | completed | collection_comparison node, axis table + per-axis summaries, checks; 351 tests; not run live |
| M7 Images | completed | Serper image search, user-agreed fallback chains, D9 verification, Visual Research in every report; 376 tests; not run live (no SERPER_API_KEY) |
| M7.5 Template + PDF | completed | Content-driven PDF in the user's design B (WeasyPrint + Jinja2), header data, venue/show date, `--pdf`; 394 tests; no live calls |
| M8 Streamlit | completed | Guided form + library + scoped free question, cache-only default, live progress, report in design B, PDF/MD/JSON downloads; 427 tests; no live calls |
| M9 Golden runs + README | completed | 10 live golden runs in the library, offline acceptance tests, README; 457 tests |

## Milestone log
<!-- After each milestone: what was built, how to run, test results, deviations from DECISIONS.md -->

## M0 — Setup
**Built:**
- `pyproject.toml` — uv Python project configured for Python 3.12
- `.gitignore` — excludes virtual environments, secrets, caches, and cache database
- `.env.example` — defines required API, model, and cache environment variables
- `data/seed/` — reserved directory for hand-curated seed knowledge
- `data/runs/` — reserved directory for golden run JSON fixtures

**How to run:**
- Install dependencies: `uv sync`
- Lint: `uv run ruff check .`
- Tests: `uv run pytest`

**Tests:**
- `uv run ruff check .` — passed
- `uv run pytest` — passed (0 tests collected)

**Deviations from DECISIONS.md:** none
**Open questions:** none
**Suggested commit message:** M0: initialize Python project and development tooling

## M1 — Models + query schema
**Built:**
- `src/models/query.py` — research intents, targets, season types, lines, and query validation
- `src/models/collection.py` — brand, tenure, collection, source, claim, and image Pydantic models
- `src/models/report.py` — structured report and report-section models
- `src/utils/seasons.py` — pure season normalization with ambiguity and compact-code support
- `src/reports/registry.py` — pluggable report specifications for every intent
- `tests/test_m1_models.py` — schema coverage, duo support, season cases, and report registry tests

**How to run:**
- Lint: `uv run ruff check .`
- Tests: `uv run pytest`

**Tests:**
- `uv run ruff check . && uv run pytest` — passed; Ruff clean and 27 pytest tests passed

**Deviations from DECISIONS.md:** none
**Open questions:** none
**Suggested commit message:** M1: implement models, season normalizer, and report registry

### M1 re-check (2026-11-30)
**Bugs found and fixed:**
- `src/utils/seasons.py` — rewritten. Before: compact codes lost the year (`FW2007` → year `None`); `FW07`/`SS26`, `F/W`, `A/W`, `S/S`, `Prefall`, `Autumn`, `Spring` returned nothing; `Fall-Winter`/`Fall Winter` were wrongly flagged ambiguous; couture never mapped to `COUTURE_SS`/`COUTURE_FW`. Now all handled; bare "Fall" (Pre-Fall vs FW) and bare "Couture" (SS vs FW couture) return every candidate with `ambiguous=True`. Two-digit years (`FW07`, `SS26`) resolve against an optional `reference_year` (the query's `as_of_date` year): the latest matching year up to `reference_year + 2`, flagged `year_inferred=True`. Without a reference year the year stays `None`. No brand-specific cut-off: houses with pre-war collections (e.g. Chanel) are in scope.
- `src/models/collection.py` — `SeasonRef.season_type`, `Collection.line` and `Collection.season_type` use the `SeasonType`/`Line` enums again instead of duplicated `Literal`s. Added invariants: `BrandTenure` needs ≥1 director and ≥1 line, `end_date ≥ start_date`, `last_collection` year ≥ `first_collection` year; `BrandLine.active_to ≥ active_from`; a `Claim` with `kind="fact"` needs ≥1 `source_id` (hard rule).
- `src/models/query.py` — `ResearchQuery` enforces D6 target counts (comparison ≥2, general_topic 0 + topic, all others exactly 1) and fills `comparison_axes` with the brief §2.4 dimensions when a comparison names none (`DEFAULT_COMPARISON_AXES`).
- `tests/test_m1_models.py` — fixed the test broken by required `last_verified`; the query-shape test now builds real targets for every brief §2.1 / D0 example (it used empty targets before); added tests for season years, compact/couture codes, target counts, default axes, tenure/line invariants and unsourced facts; fixtures use a fictional house instead of real names with fake URLs.
- Checked: every row in `data/seed/*.json` validates against the M1 models.

**Tests:** `uv run pytest tests/test_m1_models.py` — 76 passed. Full suite: 78 passed, 5 failed (all in `tests/test_m2_resolver.py`, already failing before this re-check). `uv run ruff check .` — 1 error, in `src/resolvers/entity_resolver.py` (M2).
**Deviations from DECISIONS.md:** none
**Open questions:** none
**Suggested commit message:** M1: fix season normalizer and add model invariants

## M2 — Seed + resolver
**Built:**
- `src/resolvers/entity_resolver.py` — rewritten. Loads seed through the M1 Pydantic models (`SeedData`, with cross-reference checks). Season resolution uses `first_collection`/`last_collection` on a chronological show-month key, so per-line boundaries work (FW2012: RTW → Gaytten, couture → Raf Simons). Explicit outcomes: `resolved | ambiguous | conflict | line_not_active | unknown_in_seed`. Line is inferred from the season type (couture → `couture`, Pre-Fall/Resort → `pre_collection`, else `womenswear_rtw`); with no line given it names other lines' directors that season, and falls back to an active line when RTW didn't exist yet (Dior FW1955 → couture). Period queries are split by line, then by tenure; brand + director (no season) gives the era; director alone gives the career across brands. Boundary notes (first/last collection on a line, previous tenure) are derived from data. No house-specific code (enforced by a test).
- `src/utils/seasons.py` — added `season_key`, `default_line`, `season_for_line`, `LINE_SEASON_TYPES`.
- `src/models/collection.py` — `BrandLine.active_from` optional (`None` = line existed, start not recorded); `Brand`/`CreativeDirector` gain `aliases`, `source_url`, `last_verified`; `BrandTenure.last_collection_note` (neutral, sourced context).
- `data/seed/*.json` — re-verified 2026-11-30 (web): fixed shared boundary seasons and wrong first/last collections (e.g. Chiuri first = SS2017, interim duo last = Couture FW2016, Gaytten covers Couture FW2011 → FW2012, Raf Simons appointed 9 Apr 2012, Ferré's last = SS1997 shown Oct 1996); Dior RTW starts 1967 (Miss Dior) so Christian Dior / YSL rows are couture-only; Dior menswear line from c. 1970 (seed covers it from 2000); Dior `pre_collection` line added, covered from Chiuri onward; Anderson's Dior tenure split into menswear (from 17 Apr 2025) and womenswear/couture/pre (from 2 Jun 2025); generic brand-page sources replaced with person pages or press articles; unverifiable URLs replaced.
- `tests/fixtures/maison_test.json` — fictional house, rewritten to be consistent: one director for all lines → couture closes → new director for menswear + couture (couture reopens) → first director returns.
- `tests/test_m2_resolver.py` — E1–E4, G2 split, G3 career, Dublin Pre-Fall 2027, line_not_active vs unknown_in_seed, D4 invariant (seed + fixture), seed validation, fictional-house lifecycle, no-hardcoding check.

**How to run:**
- `uv run ruff check . && uv run pytest`

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 116 tests passed (76 M1, 40 M2).

**Deviations from DECISIONS.md:**
- D4 table lists Christian Dior and YSL as "womenswear, couture"; seed has them couture-only because Dior's RTW line only started in 1967 (source in `brand_lines.json`).
- `BrandLine.active_from` is optional (D4 lists it as required) so an unrecorded start is not reported as "line didn't exist".
- E2 wording: per user decision (2026-11-30), FW2011 resolves to Galliano's last collection with a neutral note ("left Dior on 1 March 2011… shown without him"); no dismissal/controversy wording. **Superseded by DECISIONS v5 D11 (2026-12-02):** the note now reads "Dior dismissed John Galliano on 1 March 2011…" (see M4.1).

**Seed caveats (verify before relying on day precision):**
- Pre-1996 appointment days (YSL, Bohan, Ferré start/end) and Bohan last / Ferré first collection (Couture SS1989 / Couture FW1989) come from Wikipedia-level knowledge, not a press source.
- Day values for some appointments are approximate (Galliano 1996-10-01, Slimane 2000-07-17, Van Assche 2007-04-01, Anderson at Loewe 2013-09-01 and 2025-03-17). Resolution only uses years for periods and collections for seasons, so results are unaffected.
- Season show months are a convention (`season_key`); only their order matters.

**Open questions:** see below
**Suggested commit message:** M2: verify seed data and rewrite deterministic entity resolver

## M3 — Query parser
**Built:**
- `src/agents/query_parser.py` — `parse_query()`: LLM extraction (`QueryExtraction`, strict structured output; the model only copies what the user wrote, never infers designers) → deterministic normalizer (seasons via `normalize_season` with `as_of_date` for two-digit years; ambiguous seasons kept as `season_candidates`; periods via `parse_period`; "this/last/next season" via `relative_season`; brand/director names canonicalized against seed; houses outside the seed kept as written) → M2 resolver per target (`resolved_director_ids`, `resolution_outcome`, notes). Never raises: failures come back in `ParseResult.errors`.
- `src/llm/client.py` — `StructuredLLM` protocol + `OpenAIStructuredLLM` (OpenAI SDK 3.60 `responses.parse(..., text_format=...)` → `output_parsed`); SDK errors and refusals become `LLMError`.
- `src/config.py` — `MODEL_FAST` / `MODEL_SMART`, `LLM_TEMPERATURE` (default 0; empty = omit for models that reject it), `OPENAI_API_KEY`; missing values raise `ConfigError`.
- `src/utils/seasons.py` — `relative_season`, `relative_season_offset`, `parse_period`.
- `src/models/query.py` — `SeasonRef` moved here (re-used by `collection.py`); `ResearchTarget.season_candidates` and `resolution_outcome`; `ResearchQuery.season_context` and `parse_notes`; `ResolutionOutcome` shared with the resolver.
- `src/resolvers/entity_resolver.py` — resolves every candidate of an ambiguous season (outcome `ambiguous`); public `find_brand` / `find_director`.
- `scripts/live_eval.py` — runs the 13 D13 queries (or ad-hoc ones) against the real API with parser-level checks.
- `tests/test_m3_query_parser.py` — mocked LLM; all D13 parser checks end-to-end, normalizer cases, error paths, OpenAI adapter with a fake client, season/period utils.
- `pyproject.toml` / `uv.lock` — added `openai`, `python-dotenv`. `.env.example` — added `LLM_TEMPERATURE`.

**How to run:**
- `uv run ruff check . && uv run pytest`
- Live (uses API credits): `uv run python scripts/live_eval.py` or `uv run python scripts/live_eval.py "Dior FW2011"`

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 169 tests passed (M3: 53). `live_eval.py` smoke-tested without a key (fails cleanly with a config error); **not yet run against the real API**.

**Deviations from DECISIONS.md:** none. Interpretation choices:
- "This season" = the latest main runway season (SS/FW) shown on or before `as_of_date` (30 Nov 2026 → SS 2027). The in-store season would be FW 2026.
- The parser sends only the question to the LLM (no date), so identical questions give identical requests (helps the M4 cache).

**Open questions:** none
**Suggested commit message:** M3: add LLM query parser with deterministic normalizer and resolver hookup

## M4 — Search + cache + graph skeleton
**Built:**
- `config/source_tiers.yaml` — D8 tiers extended per user (2026-11-30): museums/archives tier 1; trade press, critics/editorial and general press tier 2; forums and social media blocked; everything else tier 3. Publisher names make "independent" mean different publishers, not different domains.
- `src/utils/source_utils.py` — `SourceClassifier` (tier, publisher, source type, blocked reason by domain), `url_key` for de-duplication. Houses' own sites come from seed `Brand.official_domains`, not from code.
- `src/models/collection.py` / `data/seed/brands.json` — `Brand.official_domains` (dior.com, loewe.com).
- `src/tools/web_search.py` — `SearchResult`, `SearchProvider` protocol, `TavilySearchProvider` (REST `POST /search`, Bearer key, via `httpx2`), `make_search_provider()` from `SEARCH_PROVIDER` / `TAVILY_API_KEY`.
- `src/tools/cache.py` — SQLite cache (`data/cache.sqlite`, gitignored) keyed by request hash; `CachedSearchProvider`, `CachedStructuredLLM`; `CACHE_MODE` read_write / read_only / off.
- `src/models/research.py` — `SearchTask`, `ResearchPlan`, `RetrievedResult`, `EvidenceItem`, `RejectedResult`, `TaskCoverage`.
- `src/agents/research_planner.py` — deterministic plan: one task per target (or one for general_topic), query templates per kind (collection / person / brand_period / brand_director_era / brand / general_topic) filled from the parsed query and seed tenures; 3 query rounds (search + 2 retries); relevance terms (brand + aliases, designer, year). Seasons not shown yet as of `as_of_date` also get an announcement query (D1).
- `src/agents/researcher.py` — runs one round of searches sequentially; a failing query goes to errors, the rest still run.
- `src/agents/validator.py` — deterministic evidence validation: block forums/social media, drop pages that don't mention the task's brand/designer/year (accent-insensitive, whole words), de-duplicate URLs, assign tier/publisher, rank (tier, then score), number sources S1…, coverage per task (≥ 2 independent tier-1/2 publishers = sufficient).
- `src/graph/state.py`, `src/graph/workflow.py` — LangGraph: query_parser → entity_resolver → research_planner → web_research → evidence_validator (→ web_research while insufficient and retries < 2). Every node catches its own errors; missing search key degrades to "search unavailable".
- `src/agents/query_parser.py` — `parse_query(..., resolve=False)` and `resolve_targets()` so tenure resolution runs in its own graph node.
- `src/cli.py` — `python -m src.cli "<query>" [--as-of YYYY-MM-DD] [--show-rejected] [--json]`: resolved target, research plan, validated sources, coverage, errors.
- `tests/test_m4_search_graph.py` — tiers, blocking, Tavily adapter (httpx2 MockTransport), cache modes, planner (D13 queries), validator, researcher, graph (retry loop, degradation, node crash), CLI. Fixture search results use `.invalid` domains.
- `tests/fixtures/maison_test.json` — official domain for the fictional house.
- `pyproject.toml` / `uv.lock` — added `langgraph`, `pyyaml`, `httpx2`. `.env.example` — `SEARCH_PROVIDER`, cache mode comment.

**How to run:**
- `uv run ruff check . && uv run pytest`
- CLI (needs `OPENAI_API_KEY`, `MODEL_FAST`, `TAVILY_API_KEY` in `.env`; uses API credits): `uv run python -m src.cli "Dior Fall/Winter 2007"`
- Without keys the CLI does not crash: it reports the missing configuration under Errors.

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 232 tests passed (M4: 63). **Not yet run against the real Tavily/OpenAI APIs** (keys to be added by the user).

**Deviations from DECISIONS.md:**
- D8 tier list extended and a `blocked` category added (user decision 2026-11-30): forums and social media are never evidence (D8 had them as tier 3). Blogs and other unlisted sites stay tier 3.
- D8 split by user decision: M4 does the deterministic source checks (tier, blocking, relevance, de-duplication, coverage). Claim extraction and the claim-level checks that need it (date consistency across sources, tenure consistency against seed, seed freshness) move to M5.
- `Brand.official_domains` added to the seed so "official brand sites" (D8 tier 1) is data, not code.
- Search is open web with ranking by tier (user choice), not restricted to trusted domains.
- `CACHE_MODE=read_only` serves cache hits only and never calls a live API (a miss is an error); D10 does not say what a miss does.
- `langgraph` brings `langchain-core` as its own dependency; our code does not import LangChain.

**Open questions:** none
**Suggested commit message:** M4: add search provider, cache, deterministic planner and validator, LangGraph skeleton and CLI

## M4.1 — Search-quality fixes (from the first live search run)
First live run of the search layer (2026-12-02, Tavily only, parsed query built by hand, no LLM): "Dior FW2007", "Dior FW2016", "Who is John Galliano?", "Dior in the 1990s". It showed wrong-season pages counted as evidence, Pinterest country domains slipping through, retries filled with video/social results, menswear aliases accepted for womenswear tasks, and period tasks accepting any page that mentions the brand.

**Built:**
- `src/utils/seasons.py` — `find_season_mentions()`: season + year named in a URL slug or title (`resort-2007`, `spring-2016-ready-to-wear`, `pre-fall-2016`, `haute couture autumn/winter 2016`, `fall-2007-menswear`, `FW07`, year ranges). Only a season word next to a year counts ("the rise and fall" is ignored); a bare "Fall" on a page is FW (publishers write "Pre-Fall"). `mentions_period()`: a year in range or a decade inside/around it ("1990s", "'90s", "90s").
- `src/agents/validator.py` — per task, a kept page is `counted`, `season_unconfirmed` or `background`; only `counted` pages feed coverage. Collection tasks: URL/title naming another season, year or line → rejected (`wrong season: …`); no season named → `season_unconfirmed` (context). Period tasks: no year/decade of the period in title/URL/content → `background`. A page whose URL/title uses another line's name (`task.excluded_terms`) → rejected (`other line: …`). Ranking puts counted pages first.
- `src/models/research.py` — `SearchTask.seasons / season_year / line / year_from / year_to / excluded_terms`; `EvidenceItem.status_by_task`, `notes`, `counts_for()`; `TaskCoverage.context_source_ids`; coverage notes say how many pages are context only.
- `src/agents/research_planner.py` — fills those fields (FW on the couture line is checked as Fall Couture); brand terms are line-aware; runway-style query in retry 1 (`<runway name> Fall 2007 Ready-to-Wear`, `… Spring 1999 Couture`); interim duos: every name in the queries ("Lucie Meier and Serge Ruffieux …").
- `src/models/collection.py` / `data/seed/brands.json` — `Brand.line_aliases` (alias → lines; Dior Homme and Dior Men → menswear), `Brand.runway_name` ("Christian Dior", the name in Vogue Runway URLs, as seen in the captured responses), `all_names()` / `names_for_line()` / `other_line_names()`; Dior `official_domains` + `galeriedior.com`. `src/resolvers/entity_resolver.py` — brand lookup also matches line aliases.
- `config/source_tiers.yaml` / `src/utils/source_utils.py` — blocked `platforms` matched by registrable-domain label (`pinterest` blocks pinterest.ca, pinterest.co.uk, uk.pinterest.com, …; `registrable_label()` uses a ccTLD second-level heuristic, not the Public Suffix List); `search_exclude_domains`; `SourceClassifier.strong_domains()` (tier-1/2 config domains + houses' official domains) and `search_exclude_domains()`.
- `src/tools/web_search.py`, `src/tools/cache.py`, `src/agents/researcher.py`, `src/graph/workflow.py` — `include_domains` / `exclude_domains` through the `SearchProvider` protocol, Tavily body and cache key. Every call excludes blocked platforms; retry rounds search tier-1/2 domains only.
- `src/cli.py` — context-only sources are marked "context only, not counted (T1: season unconfirmed)".
- `scripts/live_search_capture.py` — live search-layer run with hand-built queries; saves raw Tavily responses (request body without the key) to `tests/fixtures/live_search/<label>/`. `--label` is required so the baseline can't be overwritten.
- `tests/fixtures/live_search/m4/` — M4 live captures (regression baseline); `m4_1/` — the M4.1 re-run.
- `tests/test_m4_1_search_quality.py` — offline replays of the M4 captures through the Tavily adapter (MockTransport), planner and validator: FW2007 Vogue Resort 2007 / Spring 2007 RTW rejected for season, pinterest.ca blocked; FW2016 Vogue Spring 2016 RTW pages, Pre-Fall 2016 and SCMP couture rejected, ELLE counted, i-D unconfirmed; Galliano unchanged; galeriedior.com tier 1 official. Plus a Dior Homme page rejected for a womenswear task and counted for a menswear task (synthetic, `.invalid` domain; no menswear page came back live), season-mention, period, blocklist, planner, retry-filter, Tavily-body and cache-key tests.
- `tests/test_m4_search_graph.py` — `FakeSearch` accepts the domain filters; graph test pages now name their season in the URL.

**How to run:**
- `uv run ruff check . && uv run pytest`
- Live search layer, no LLM (uses Tavily credits): `uv run python scripts/live_search_capture.py --label <name>`

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 293 tests passed (M4.1: 61).

**Live re-run (2026-12-02, `m4_1/`):** retrieved = results across all rounds (with repeats); rejected and kept count distinct pages.

| Query | Rounds (retry?) | Retrieved / blocked | Rejected (season · line · relevance) | Kept: counted (t1/t2/t3) + context | Coverage |
|---|---|---|---|---|---|
| Dior FW2007 | 3 (yes, both) | 25 / 0 | 4 season · 0 · 13 | 3 (2/0/1) + 1 unconfirmed | **single_source** — Vogue only (FW2007 RTW page + season index) |
| Dior FW2016 | 1 (no) | 10 / 0 | 3 couture · 0 · 1 | 4 (3/0/1) + 2 unconfirmed | sufficient — WWD, Vogue (Fall 2016 RTW pages) |
| Who is John Galliano? | 2 (yes, one) | 15 / 0 | 0 | 11 (5/0/6) | sufficient after retry 1 — BoF, WWD, Vogue |
| Dior in the 1990s | 1 (no) | 20 / 0 | 0 · 0 · 4 | 14 (4/0/10) + 2 background | sufficient — Museum at FIT, Vogue, Dior (galeriedior.com) |

Compared with M4: FW2007 went from a false "single_source: Vogue" (Resort 2007 + Spring 2007 pages) to a real one (Vogue Fall 2007 RTW); FW2016 from "4 publishers" (2 Spring 2016 pages, 1 couture) to 2 correct ones; no blocked platform came back in any call. The run also found one bug, fixed and tested: a year range hid the qualifier after it ("Fall-winter 2007-2008 - Couture" was read as FW RTW). The table re-validates the run's raw responses with that fix; it changes one tier-3 page and no coverage or retry decision.

**Deviations from DECISIONS.md:**
- Retry `include_domains` = tier-1/2 domains from `config/source_tiers.yaml` **plus** houses' official domains from the seed (D8 lists official sites as tier 1; they live in the seed by design).
- Blocklist matching uses a registrable-domain heuristic (ccTLD second-level list), not the Public Suffix List (it would need a runtime download).
- Season check reads the URL slug and title only, not body text (reviews mention other seasons in passing).
- New seed fields `Brand.line_aliases`, `Brand.runway_name`.

**Open questions:** none open (publication dates and official sites resolved in DECISIONS v5, see below).
**Suggested commit message:** M4.1: season/line/period evidence checks, pattern blocklist, domain-filtered retries, live search regression fixtures

**Observations from the live run (not blocking):**
- FW2007 stays `single_source` after both retries: the runway-style query found Vogue's page (and Vogue's season index) but no second publisher. WWD names its pages "Christian Dior RTW Fall 2016" (seen in the FW2016 results); a WWD-style query might find FW2007 there.
- Much of the web's "Dior Fall 2007" is the couture show; "Dior FW2007" resolves to RTW (D-rules), so those pages are now rejected, as intended.
- Period relevance is still loose for tier 3: "Dior" anywhere + any 1990s year passes (a cyberpunk book, two theses). Tier-1/2 coverage was not affected.
- Some counted tier-1 pages are general (Vogue's Fall 2007 RTW season index, FIT's 1990–1999 timeline, Vogue's "90s fashion history"); claim extraction in M5 will show whether they hold anything about the target.

### M4.1 follow-up — DECISIONS v5 (2026-12-02)
**Built:**
- D8 official house sites, "looked up first": `SearchTask.site_searches` (`SiteSearch {query, domains}`), run in the **first** search round next to the open-web queries, each restricted to the house's `official_domains` from the seed. One per task kind: collection "Dior Fall 2007 Ready-to-Wear show", period "Dior 1990s", era "<director> Dior", brand "Dior history", person: one per career house ("Jonathan Anderson Dior" on dior.com/galeriedior.com, "Jonathan Anderson Loewe" on loewe.com). Houses outside the seed get none. CLI shows them as "official site: … [domains]". (`src/models/research.py`, `src/agents/research_planner.py`, `src/agents/researcher.py`, `src/cli.py`)
- D8 "one of the two sources, never both": coverage is sufficient only with ≥ 2 tier-1/2 publishers **and** ≥ 1 that is not a house's own site (`TaskCoverage.independent_publishers`). House site alone → single_source ("only the house's own site"). A house's domains are one publisher (dior.com + galeriedior.com = "Dior"). (`src/agents/validator.py`)
- D11 career exits: seed note for Galliano's last Dior collection now reads "Dior dismissed John Galliano on 1 March 2011; the FW2011 ready-to-wear collection was shown on 4 March 2011 without him" (the source, a Washington Times report on the firing, is unchanged; "designed under his supervision" dropped). Test guards that seed exit notes give no causes. (`data/seed/tenures.json`, `tests/test_m2_resolver.py`)
- Tests: official-site planning per task kind, first-round-only site searches, house-only vs house + independent coverage, graph round-0 filters; M4 graph test counts the site search.

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 300 tests passed.

**Not re-run live:** the official-site searches haven't hit Tavily yet. Re-validating the `m4_1/` captures with the new coverage rule changes no verdict; "Dior in the 1990s" now reads "3 tier-1/2 publishers incl. the house's own site (2 independent)".

**Left for M5 (D8/D11 v5, report side):** claim-level `verified` needs an independent source (coverage already enforces it per task); claims taken from a house site are labelled as the house's own framing; a fact missing from a house site is not evidence it didn't happen; exit wording ("dismissed" / "left", no causes) in generated text; show-date consistency from source content.

## M5 — Analysis + report
**Built:**
- `src/agents/claims.py` — claim extraction with MODEL_FAST (one structured call per task over the task's counted sources; each claim bound to the source ids it came from) and `ClaimChecker`: drops claims with no valid source id (D8), applies D11 content rules, sets status per D8 v5 (≥ 2 tier-1/2 publishers incl. one independent → verified; one, or the house alone → single_source; tier 3 only → unverified), labels source opinions as a critic's view or the house's own framing. Cross-claim checks: different show dates → `conflicting` + gap (D8); a source crediting another seed designer → `conflicting` + gap, seed kept (D4); an appointment/exit newer than the seed's `last_verified` and not in the seed → "Seed may be out of date" (D4).
- `src/agents/fashion_analyst.py` — `fashion_analysis` logic: seed tenure facts for every target (resolver notes made readable, cited to the seed rows' `source_url`s; inline "(source: …)" becomes its own source; gap-type notes go to Gaps), D1 announced-collection notice, claim extraction + checks, grouping (period/era reports by director tenure, never blended, with an "Across the period" bucket; comparison by target), D11 uneven-evidence note, and MODEL_SMART interpretation paragraphs for the spec's analysis sections, accepted only when they rest on existing claim ids.
- `src/agents/report_generator.py` — deterministic report assembly (no LLM) following the intent's `ReportSpec`, and Markdown rendering: facts with `[S#]` and status, "Critic's view" / "House framing (house)" labels, "Analysis (AI interpretation)" subsections with the sources they rest on, Visual Research placeholder (M7), Gaps & Conflicts and References always present, context-only sources listed apart, Errors section.
- `src/reports/registry.py` — `ReportSpec` gains `section_guides` (what each section holds, shown to the extractor), `overview_section`, `tenure_section`, `analysis_sections`, `split_by`; validated (Gaps & Conflicts + References required, every content section has a guide).
- `src/models/analysis.py` — strict LLM schemas (`ClaimExtraction`, `AnalysisDraft`; no defaults, like M3) and `AnalysisResult` / `SectionedClaim`.
- `src/models/collection.py` — `Claim.origin` (web / seed / ai), `attribution` (critic / house), `notes`. `src/models/report.py` — `ReportSection.analysis` / `subsections` / `note`; `ResearchReport` gains `raw_query`, `as_of_date`, `notices`, `context_sources`.
- `config/content_rules.yaml` — D11 safety net as data: excluded topics (allegations, legal proceedings, …), max quoted words (6), max words copied from a source (12).
- `src/resolvers/entity_resolver.py` — `TenureSpan.source_urls` (seed rows' sources) so tenure facts can be cited.
- `src/graph/` — `fashion_analysis` and `report_generator` nodes; `evidence_validator` → `fashion_analysis` → `report_generator` → END. A plan with nothing to search also goes to the report (seed facts). State gains `analysis`, `report`.
- `src/cli.py` — prints the Markdown report by default; `--trace` shows the M4 pipeline view plus an analysis summary (claims kept, dropped and why).
- `tests/test_m5_report.py` — 39 tests: status rules, checker (unsourced, opinions, section mapping), content rules, show-date / tenure conflicts, seed freshness, end-to-end collection report, LLM failure and no-search degradation, missing model, interpretation checks, period split + uneven evidence, E2 seed fact, G2 order, D1 notice, every intent renders Gaps + References, spec validation, no house names in the new modules, CLI. Web claims use the fictional Maison Test house on `.invalid` domains; real houses only through seed facts.
- `tests/test_m4_search_graph.py` — fake LLM answers the new schemas; CLI test uses `--trace`.

**How to run:**
- `uv run ruff check . && uv run pytest`
- Report (needs `OPENAI_API_KEY`, `MODEL_FAST`, `MODEL_SMART`, `TAVILY_API_KEY`; uses credits): `uv run python -m src.cli "Dior Fall/Winter 2007"`; pipeline view: add `--trace`.

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 339 tests passed (M5: 39). **Not run against OpenAI** (`OPENAI_API_KEY` is empty): prompts and the strict schemas are untested on the real model. Seed-only reports (no search, no LLM) checked by hand for Dior FW2011, Dior 1990s and Dior Pre-Fall 2027.

**Deviations from DECISIONS.md:**
- D8's LLM claim extraction runs inside `fashion_analysis`, after the retry loop, so it runs once per task instead of on every validator pass. The deterministic claim checks (dates, tenure, seed freshness) run there too.
- `report_generator` uses no LLM (D3 lists MODEL_SMART for "report"): the report is assembled from claims so every sentence is traceable. MODEL_SMART writes only the "Analysis (AI interpretation)" paragraphs, in `fashion_analysis`.
- Seed facts are shown as *tenure data* (D4: source of truth), cited to the seed rows' own sources, rather than given a D8 status (many seed rows cite Wikipedia, tier 3).
- Only counted sources go to claim extraction; context-only sources (season unconfirmed, background) are listed under References but give no claims.
- D11 content rules are also enforced after the LLM (`config/content_rules.yaml`); dropped claims are listed in `--trace` only, not in the report.
- Comparison intent: per-target overview and uneven-evidence note only; the comparison section is M6. Visual Research is a placeholder until M7.

**Open questions:** none.
**Suggested commit message:** M5: claim extraction and checks, AI interpretation, deterministic report generator for all intents

## M6 — Comparison
Agreed with the user before starting (2026-12-02): a comparison section only when the question asks for one (every other intent stays about its own target); grouped axis searches (a few per side, not one per axis); default axes = brief §2.4 (8), or only the axes the user names; a summary table; 2+ sides; no winner. No live API calls in this milestone (user request: credits are limited).

**Built:**
- `src/agents/research_planner.py` — comparison queries only: each side's first round gets its axes in groups of 3 (`AXES_PER_QUERY`), e.g. "John Galliano Dior creative direction design philosophy silhouette"; 8 default axes → 3 extra queries per side; brief axes mapped to search words (`AXIS_WORDS`), user axes searched as written.
- `src/agents/comparison.py` — `collection_comparison`: MODEL_SMART gets each side's claims (from fashion_analysis, grouped by target, incl. tenure data) and the axes, and returns per axis: per side keywords + a 1-2 sentence summary with claim ids, and a comparison paragraph. Checks: a side's summary may rest only on its own claims (another side's or unknown ids are dropped; no claims left → no summary); no evidence → "no evidence found" + one gap line per side listing the axes; a comparison paragraph needs evidence on ≥ 2 sides; D11 content rules; axis and side names matched case-insensitively; unknown axes ignored. No sourced claims → no LLM call. Prompt: neutral, no ranking, say when evidence is uneven.
- `src/models/comparison.py` — strict LLM schema (`ComparisonDraft`) and the checked result (`Comparison`, `ComparisonAxis`, `ComparisonCell`).
- `src/agents/report_generator.py` — "Comparison" section: axis × side table (keywords + citations, "—" = no evidence), then per-axis details (side summaries, "Comparison (AI interpretation)" with the sources it rests on); axes with no evidence on any side appear in the table only. Comparison gaps go to Gaps & Conflicts.
- `src/reports/registry.py` — `COMPARISON` is a generated section; the spec check requires it exactly when `includes_comparison`. `src/models/report.py` — `ResearchReport.comparison` is now a `Comparison`.
- `src/graph/` — `fashion_analysis` → `collection_comparison` (comparison intent only) → `report_generator`; state gains `comparison`.
- `src/cli.py` — `--trace` shows axes × sides, cells with evidence and dropped summaries.
- `tests/test_m6_comparison.py` — 12 tests: grouped axis queries (default and user axes), none for other intents, end-to-end report (table, summaries, cross-side citation dropped, single-side axis has no comparison, gaps, rendering order), LLM failure, three sides, non-comparison queries never call the comparison step, no LLM call without claims, content rules, spec check, no house names, trace line.

**How to run:**
- `uv run ruff check . && uv run pytest`
- Live (uses credits, ask first): `uv run python -m src.cli "Galliano Dior vs Anderson Dior"`

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 351 tests passed (M6: 12). Not run against the real APIs.

**Deviations from DECISIONS.md:** none. (D7's node is used as specified; the comparison table is an addition the user asked for.)
**Open questions:** none.
**Suggested commit message:** M6: collection_comparison with axis table, per-side summaries and evidence checks

## M7 — Images
Agreed with the user before starting (2026-12-02/03): every report should show at least one image. If the target itself has no verified image, the next most relevant key of the query is used (its image verified for that key, captioned as such) rather than showing an unverified image. Agreed order: collection → its designer(s) → house; designer at a house → designer → house; period → its designers → house; person → portrait → houses they led; house → house → current creative director; comparison: each side its own chain; general topic: the topic only. No live API calls (credits limited; SERPER_API_KEY is empty).

**Built:**
- `src/tools/image_search.py` — `ImageSearchProvider` protocol, `SerperImageProvider` (POST `google.serper.dev/images`, `X-API-KEY`; keeps image URL, source page URL, page title, size), `make_image_provider()` from `SERPER_API_KEY`. `src/config.py` — `serper_api_key()`.
- `src/tools/cache.py` — `CachedImageProvider` (namespace `images`; read_only serves cache hits without a key).
- `src/models/research.py` — `ImageStep` / `ImageChain`, `ResearchPlan.image_chains` (one per target). `src/models/collection.py` — `ImageReference` gains `subject`, `target`, `fallback_note`, `source_title`, `source_publisher`, `source_tier`.
- `src/agents/research_planner.py` — builds each target's chain in the agreed order. Step 0 carries the D9 checks (brand terms, line-aware; season/year/line for collections, with other-line names excluded; year range for periods); fallback steps check the fallback subject (designer or house name) and carry a caption note, e.g. "Not from this collection: Lucie Meier & Serge Ruffieux, its designer(s) of record."
- `src/agents/images.py` — `image_research`: runs each chain step by step and stops at the first step with a verified image, so a fallback costs a search only when needed. D9: blocked platforms dropped; verified only if the source page is tier 1/2 and its title/URL names every required term and, when set, the target season (same season check as M4.1) or a year in the period. Up to 6 verified images per report, shared between targets (comparison: ≥ 1 per side when found), de-duplicated; up to 3 unverified step-0 candidates per target are kept in the state (for a collapsed UI section, M8) but never shown in the report body. No verified image after all fallbacks → a gap line. Only URLs; nothing is downloaded.
- `src/agents/validator.py` — `season_verdict`, `identity_text`, `mentions_any` made public and shared with image checks.
- `src/reports/registry.py` — Visual Research in every report type, right after the overview section; the spec check requires it.
- `src/agents/report_generator.py` — Visual Research: verified images as Markdown images with subject, linked source, tier and the reason it is verified, fallback note as a quote; number of hidden unverified candidates; "Image search is disabled: …" or "No verified image found" otherwise (also in Gaps).
- `src/graph/` — `image_research` node after the text search loop (evidence_validator → image_research → fashion_analysis); `WorkflowDeps.images` / `images_unavailable`; state `images`, `image_notes`. No key → disabled note, not an error (D2).
- `src/cli.py` — `--trace` lists verified images (and which used a fallback) and image notes.
- `tests/test_m7_images.py` — 25 tests: Serper request/parsing/errors, missing key, cache modes, chains for every intent in the agreed order (real seed: queries only), D9 verification cases, stop at first verified step, fallback with caption, all-fail gap + search error, caps/dedupe/one per side, report rendering, disabled search, Visual Research in every spec, trace, no house or platform names in the module.

**How to run:**
- `uv run ruff check . && uv run pytest`
- With images (needs `SERPER_API_KEY`; uses credits, ask first): `uv run python -m src.cli "Dior Fall/Winter 2007"`

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 376 tests passed (M7: 25). Not run against Serper (no key).

**Deviations from DECISIONS.md:**
- D7: a new node, `image_research`, between the text search loop and `fashion_analysis` (D7 lists no image node). It runs once, so retries never repeat image searches.
- D9 (user decision): when the target has no verified image, an image of the next most relevant key is shown, verified for that key and captioned as not being of the target. Unverified images are hidden from the report body (D9's "or hidden") and kept in the state for a collapsed UI section.
- D9 for fallback and person images: the source page must name the person or house (there is no season to check).
- D11: every report type gets a Visual Research section (user request: at least one image per report).

**Open questions:**
- **Embedding images in the PDF (for M7.5)** — resolved 2026-12-03: DECISIONS v6 D9 (images fetched in memory only while rendering a PDF; PDFs to gitignored `output/`). Added to DECISIONS.md by Claude at the user's request; `output/` added to `.gitignore`.

**Suggested commit message:** M7: Serper image search with fallback chains, D9 verification and Visual Research in every report

## M7.5 — Report template + PDF
Agreed with the user before starting (2026-12-03): the user's designs (`docs/design/pdf-report-templates/`: A Rose Édition, B Cut with one page per report type + a references page, C Rose Grid). Decisions: **B** first (A and C liked, to be added later as themes); **WeasyPrint**; sections with nothing found are **not shown** in the PDF (they stay listed under Gaps & Conflicts); **venue + show date** added to the claims; **installed system fonts** (no font download). The user's key requirement: a fixed template breaks on long or short reports, so pages are built from the content, not filled into fixed slots. No live API calls.

**Built:**
- `templates/report_b/report.html.j2` + `report.css` — theme B as components that render only when the report has content for them: masthead; hero (headline sized by its longest word, subtitle/status badge/“Houses covered”/“This season resolved as” in the right column, or inline for periods); key-facts strip (only the facts present); career / creative-director timeline (one cell per stint, dismissal highlighted); "Who led the house" band (widths by years); uneven-evidence bars; numbered sections (label column + content, split reports as tenure/side columns, general-topic themes as A/B/C/D cards, AI interpretation in italic serif with the sources it rests on, status markers ■ □ ■ ⬚); image grid (1 → large, 2, 3+); comparison table; gaps list; references page with legend, sources table, context sources and image credits. Paged media: running page header (report title), "Sources → References · 02 / 05" footer, no breaks inside small blocks, section labels kept with their content. Colours and fonts are CSS variables at the top of `report.css` (resolved in Python, since WeasyPrint does not resolve var() in font shorthands and page margin boxes), so A and C can be added as new theme folders.
- `src/reports/pdf.py` — `render_html` (Jinja2, autoescaped report text), `page_sections` (spec order, empty sections dropped, Gaps always, tenure-data lines not repeated when the header draws them), `fetch_images` (verified images only, into memory, image/* and ≤ 8 MB, failures skipped → link card), `write_pdf` (WeasyPrint with a URL fetcher that serves only those in-memory images and never opens a connection), `default_pdf_path` (`output/<title>-<YYYYMMDD>.pdf`), `load_weasyprint` (points macOS at Homebrew's Pango/GLib when needed).
- `src/reports/header.py` + `src/models/report.py` — `ReportHeader` (`KeyFact`, `TimelineEntry`, `TenureBand`, `SideHeader`) built deterministically per intent from the query, tenure data and sourced claims: collection house/line/director + venue · date (best-status, non-conflicting claim, cited) + announced status (D1); person timeline = seed tenures + sourced career events (appointed / dismissed / left, matched by full name), houses covered; period/era tenure bands; house timeline by stint; general-topic season; comparison sides (surname headlines, full names when they clash; years in role = union of stints).
- `src/models/analysis.py`, `src/agents/claims.py`, `src/agents/fashion_analyst.py` — claims gain `venue` (extraction field); `show_date`, `venue` and `career_event` are kept on the analysis claims for the header.
- `src/agents/report_generator.py` — builds the header; a lone "Across the period" group is flattened into its section.
- `src/cli.py` — `--pdf [PATH]` also writes the PDF (WeasyPrint is imported only then).
- `scripts/render_sample_pdfs.py` — fictional sample reports (collection, period, person, comparison, general topic) to `output/samples/`, `--png` for page images; no network. For previewing template changes.
- `pyproject.toml` / `uv.lock` — `weasyprint`, `jinja2`; dev `pypdfium2` (page rendering in tests/samples). `.gitignore` — `output/` (D9 v6), `.DS_Store`.
- `tests/test_m7_5_pdf.py` — 18 tests: header per intent (sourced venue/date, conflicting date ignored, announced, person timeline merge + dismissal highlight + full-name matching, period bands, house stints, comparison sides/years, topic), empty sections dropped, images/comparison only with content, no repeated tenure lines, HTML escaping and present-only blocks, comparison table, CSS variables and sizes, in-memory image fetch, PDF write with embedded + missing image, fetcher never connects, output path, `--pdf`.
- `tests/test_m5_report.py`, `tests/test_m6_comparison.py` — `ClaimDraft` fixtures gain `venue`.

**How to run:**
- `uv run ruff check . && uv run pytest`
- Sample PDFs, no network: `uv run python scripts/render_sample_pdfs.py` (→ `output/samples/`)
- Real report + PDF (uses credits, ask first): `uv run python -m src.cli "Dior FW2016" --pdf`
- Needs Pango (`brew install pango` on macOS; already installed on this machine).

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 394 tests passed (M7.5: 18). Sample PDFs for all five report types rendered and checked page by page against the design.

**Deviations from DECISIONS.md:**
- D11 names Markdown and Streamlit as outputs; the report is now also a PDF (user request).
- D9 v6 applied: images fetched in memory only while rendering the PDF.
- Fonts were the machine's installed fonts at first; replaced by bundled fonts in the follow-up below.

**Open questions:** none.
**Suggested commit message:** M7.5: content-driven PDF report in design B (WeasyPrint), report header data, venue and show date

### M7.5 follow-up — bundled fonts and type scale (2026-12-03, user request)
**Built:**
- `templates/fonts/` (moved to `static/fonts/` in M8 so Streamlit can serve them too) — OFL Google Fonts as static TTFs with their `OFL.txt` licences: Barlow Condensed (700/800/900, headlines), Barlow (400–800 + italic, text and labels), Instrument Serif (regular + italic, AI interpretation); `fonts.css` declares them with `@font-face` for every theme.
- `src/reports/pdf.py` — the PDF's base URL is `templates/`; the URL fetcher serves bundled font files (`bundled_font()`: only font files under `templates/fonts/`, no path traversal, nothing else on disk) besides the in-memory images.
- `templates/report_b/report.css` — theme fonts switched to the bundled families; type scale: body 10.5pt, nothing below 8.5pt (labels, citations, captions 8.5pt; secondary text 9–9.5pt), AI interpretation 17pt (13.5pt when longer than 280 characters); label tracking reduced for the larger size; footer "Sources › References" (the fonts have no → glyph, so nothing falls back to a system font).
- `tests/test_m7_5_pdf.py` — +4 tests: fonts and licences present, minimum size and body size, only bundled font files readable, PDF embeds only the bundled fonts.

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 398 tests passed. The real "Dior FW2016" report re-rendered from the cache only (`CACHE_MODE=read_only`, no API calls): 5 pages, all text in the bundled fonts.
**Suggested commit message:** PDF: bundle OFL fonts (Barlow, Barlow Condensed, Instrument Serif) via @font-face; body 10.5pt, minimum 8.5pt

## M8 — Streamlit app
Agreed with the user before starting (2026-12-03): default mode "library & cache only" (no paid API call) with a clearly marked live switch; the report on screen in design B, the same template as the PDF; a session history; local only. Input: a guided form as the main path (choices from the seed, no LLM parsing), a library of ready reports, and a free-question box for live mode only with a fashion-only scope check. The app chrome follows design B (user: "sen yap, ileride değişiklik yaparız").

**Built:**
- `app.py` — `uv run streamlit run app.py`. Sidebar: mode (cache only / live, with a cost note and key status shown as set/missing only), as-of date, this session's reports. Tabs: **Guided** (report type → only its fields; houses, designers and year notes from the seed; "Ready in the library" when the choice matches a saved report, which then opens with no research), **Library** (saved reports), **Free question** (live mode only). Running shows each graph step live with a one-line result (`st.status`). Results: the report in design B (`st.iframe`, all text escaped), downloads (PDF on demand, Markdown, JSON), "Save to library" after a live run, and a **Sources & trace** tab (plan, sources with status, rejected results with reasons, coverage, unverified images collapsed per D9, errors). A cache-only run of a question never researched says so and suggests live mode; an out-of-scope question says nothing was searched.
- `src/ui/forms.py` — guided form: `form_options` (houses, designers per house, years the tenure data covers, all from the seed) and `build_query` for every report type, with errors (missing fields, reversed period, < 2 sides) and non-blocking notes (year before the tenure data, house not in it, designer not at that house → conflict).
- `src/ui/library.py` — `data/runs/*.json` (D10): `save_entry`, `load_entries` (broken files skipped), `find_entry` by `query_key` (intent, targets, topic, season context, axes; not the date, wording or resolver output). Entries hold the report (URLs only, no image files).
- `src/ui/view.py` — step labels and one-line summaries, key status (booleans only), cache-miss detection.
- `src/graph/workflow.py` — `stream_research()` yields (node, update, state) after every node; `run_research(..., query=)` takes a structured query and the parser node then makes no LLM call; `default_deps(mode=)` lets the app choose read_only / read_write.
- `src/agents/query_parser.py` — scope guard: `QueryExtraction.in_scope` (same LLM call); off-topic → `OUT_OF_SCOPE` error, no query, nothing searched.
- `src/reports/pdf.py` + template — `render_html(screen=True)`: fonts inlined as data URIs, A4-width page on a grey background, images loaded by the browser from http(s) URLs only, falling back to a link card (D9); `static/fonts/` is the single font folder for PDF and app.
- `.streamlit/config.toml` — design B theme: magenta `#d1006b` accent, white paper, black borders, square corners, Barlow / Barlow Condensed served from `static/fonts/` (static serving on; checked that it refuses paths outside `static/`).
- `pyproject.toml` / `uv.lock` — `streamlit`.
- Tests: `tests/test_m8_app.py` — 29 tests (form options and every report type, errors and notes, library key and round trip, form query skips the parser, step streaming, scope guard searches nothing, mode override, step summaries, key status without values, cache-miss detection, screen HTML fonts/images/no `javascript:` URLs, AppTest: starts in cache-only mode with free questions disabled, opens a library report without research, library tab). `QueryExtraction` fixtures in older tests gain `in_scope`.

**How to run:**
- `uv run ruff check . && uv run pytest`
- `uv run streamlit run app.py` → http://localhost:8501 (cache-only by default; live mode needs the keys in `.env` and uses credits)

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 427 tests passed (M8: 29). The guided "Dior · Fall/Winter · 2016" flow ran end to end in cache-only mode under AppTest (no API calls). Not checked by eye in a browser yet.

**Deviations from DECISIONS.md:**
- D7: the parser node is skipped when the query is already structured (guided form).
- D9 (Streamlit): unverified images sit in a collapsed list in the trace tab (links + reasons), not in the report.
- Report view: design B HTML in an iframe instead of native Streamlit widgets (user decision).

**Open questions:** none.
**Suggested commit message:** M8: Streamlit app — guided form, report library, scoped free questions, live progress, design-B report view and downloads

## M9 — Golden runs + README
Agreed with the user (2026-12-04): the full D13 set, run live once (the user approved the cost).

**Built:**
- `scripts/golden_runs.py` — runs the D13 queries live as a user would type them (through the parser), saves each report to the library `data/runs/` (the app opens them with no API call), writes the PDFs to `output/golden/` and a run summary to `output/golden/summary.json`.
- `data/runs/` — 10 golden runs (2026-12-04): Dior Fall/Winter 2007 · Jonathan Anderson at Loewe · Dior + John Galliano + Fall/Winter 2007 · Galliano Dior vs Anderson Dior · Luxury fashion trends this season · Dior FW2016 · Dior Fall 2027 · Who is John Galliano? · What was Dior like in the 1990s? · Who is Jonathan Anderson? All ran with no errors (11–73 s each).
- `tests/test_m9_golden.py` — 30 offline acceptance checks on the saved runs: every report has Gaps & Conflicts and References, every fact cites a source in the report, the D11 content rules hold, and no image source-page title is shown; 1 (Galliano inferred), 2 (Anderson at Loewe 2013–2025 era), 3 (named designer consistent with the seed), 4 (comparison with uneven-evidence flag, 15 vs 2 years), 5 ("this season" = SS 2027), E1 (Meier & Ruffieux, not Chiuri), E5 (Pre-Fall/FW ambiguity flagged, FW 2027 announced), G1 (Dior 1996–2011 in the timeline), G2 (Ferré 1990–1996 / Galliano 1996–1999), G3 (Loewe 2013–2025 and Dior 2025–present).
- `README.md` — what the agent is and how it is used (the Streamlit app: choose or type a question, read the report, download PDF/Markdown; also a CLI), setup (uv, Pango, `.env`), architecture, project layout, key decisions D0–D12, tests, limits, font licences.
- Fixes found while reviewing the golden PDFs:
  - **D11:** image captions and image credits showed the source page title, and one page was titled "…Fired by Dior After Video Rant". Captions and credits now show only what the image is of and the publisher, credits are de-duplicated by page, and every golden report is tested for this.
  - **Page flow:** a long section jumped whole to the next page, leaving the comparison's first page almost empty. Sections now flow across pages (block layout, label column positioned), and split sections with more than 6 claims are stacked rather than set side by side.

**What the golden runs show (live content varies by run):**
- Fall 2027 picked up the venue and date from sources: "Trinity College Dublin, Old Library · 4 Dec 2026" (D1).
- Galliano's timeline: 1995 Givenchy → 1996–2011 Dior → 2011 dismissed by Dior (highlighted, no cause). The Margiela years (G1) did not come up in this run's sources.
- Anderson's timeline has Loewe and Dior; JW Anderson (G3) did not come up in this run's sources.
- Dior FW2007 found tier-3 sources only this time (Vogue's page did not come back) and says so under Gaps & Conflicts.

**How to run:**
- `uv run ruff check . && uv run pytest`
- `uv run streamlit run app.py` → Library tab, or the guided form (matching choices open instantly)
- Re-run the golden set (uses credits; cached the same day): `uv run python scripts/golden_runs.py`

**Tests:** `uv run ruff check . && uv run pytest` — passed; Ruff clean, 457 tests passed (M9: 30).

**Deviations from DECISIONS.md:**
- D13 lists 1–5, E5 and G1–G3 as golden runs. E1 (Dior FW2016) is included too, so the library opens it.

**Open questions:** none.
**Suggested commit message:** M9: golden runs in the report library, offline acceptance tests, README; neutral image captions and flowing PDF sections

### After M9 — found in the app (2026-12-04)
- The user asked "j andersons dior vs j andersons loewe": the parser kept "J Anderson", the resolver did not match it to Jonathan Anderson, so both sides were unknown and the search found other people named Anderson. `EntityResolver.find_director` now also matches initials + surname ("J Anderson", "J. Anderson", "M G Chiuri", "K Van Assche") when exactly one seed designer fits. The question now resolves to Dior 2025–present vs Loewe 2013–2025.
- Possessive forms are matched too ("J Andersons", "J Anderson's", "Galliano’s"): the name is tried as written first, then without the ending, so names that end in s ("Simons", "Jones") are untouched.
- A comparison of one designer at two houses now uses the houses as the side headlines (DIOR / LOEWE) instead of the same name twice.
- Tests: +14 (471 passed).

### Design-first reports (2026-12-04, user request)
The user's point: a search engine already lists a designer's career; this agent should show where a designer or a house stands in fashion: what they made, what it changed, how it is read. The images should show the work, not only the person.
**Built:**
- **Searches:** person, era, period and house reports search the design work first ("signature designs aesthetic", "most iconic collections", "<designer> <house> collections designs", "house codes signature style iconic designs", "signature looks design language"). Biography and career searches moved to the retry rounds; the career timeline still comes from the tenure data.
- **Claim extraction** favours design substance: silhouettes, materials, techniques, motifs, references, named pieces and collections, what the work changed, how critics read it. Each claim can name the specific collection it is about (`collection_house`, `collection_season`, new strict-schema fields).
- **Report structure:** the person profile puts design first (Overview, Images, Design signature, Key collections, **Perspectives**, Influence & legacy, Career timeline, Background & training). **Perspectives** ("how critics, editors and the industry read the work and its place in fashion; each view attributed") was added to person, period, era and house reports, with an AI interpretation. The interpretation prompt asks what defines the work and where it stands in fashion, not for a career summary.
- **Images:** one identity image first (a portrait for person and era reports, else a house they led; the house for house and period reports). Then design images: the collections the report's sources name most (up to 3, two images each, searched by house + season and verified like collection images, D9), then the designer's or the house's runway as a fallback. The graph now runs `fashion_analysis` before `image_research` so the named collections are known. Collection and topic reports are unchanged.
- Tests: chain roles, collection steps from claims (most named first, items without a season skipped), identity first then collections then runway, design-first person spec, Perspectives in the specs; older planner, graph-order and image tests updated. 474 passed.
- `scripts/render_sample_pdfs.py`: the fake image titles now follow the query.
**Live refresh (2026-12-08, approved by the user):** the five affected golden runs (Who is John Galliano?, Who is Jonathan Anderson?, Jonathan Anderson at Loewe, What was Dior like in the 1990s?, Galliano Dior vs Anderson Dior) were run again with the new design-first flow. The other five are still from 2026-12-04. New cached calls: 14 OpenAI, 14 Tavily, 13 Serper. Found and fixed on the way:
- **Sources that disagree on a fact:** Galliano's graduation year was "verified" as 1988 (BoF, Hypebeast) while other kept sources say 1984. `ClaimDraft.disagreement` now carries the other version. It counts only if that value is in the cited source's page; the claim is then *conflicting* and listed under Gaps & Conflicts. This extends D8's show-date rule to other dates, numbers and names (DECISIONS v7). It depends on the model noticing the disagreement.
- **AI text** no longer talks about "the claims" or source counts (analysis and comparison prompts).
- **Key collections:** the extraction prompt asks for one claim per named collection, up to six.
- **Exit verb:** a claim about a dismissal says "dismissed", not "fired".
- **House names:** "Christian Dior Couture" in a source is shown as Dior in the career timeline.
- README flow diagram: image research now comes after the analysis.
- 483 tests pass.
**Still weak:** the 1990s report has only one design image (the 1998 pages found are tier 3, so D9 rejects them); most key-collection claims rest on tier-3 sources; the comparison overview has source-led sentences ("Britannica says…").

### The work, not the career (2026-12-08, user request)
The user's point: an empty cell for one designer reads as a judgement on them, and the reports should show a designer's art, inspirations and point of view; the career belongs in a few lines.
- **Comparison:** only themes with sourced material on every side are compared. The rest are named once under Gaps & Conflicts without naming a side. With no shared theme there is no table. The Overview guide asks for each side's approach to fashion, not appointments. The saved "Galliano Dior vs Anderson Dior" run was rebuilt from the cache with the theme filter only (no API calls).
- **New section "Inspirations & point of view"** in person, period and era reports, with an AI interpretation and its own search ("inspirations references art").
- **Person:** "Career timeline" and "Background & training" became one last section, "Career in brief", with at most three web claims (`ReportSpec.section_limits`; conflicting claims always stay). Dates are still in the header timeline.
- **Period / era:** "Who led the house" moved to the end, one web claim per tenure.
- **No "vs" in the app (user decision):** comparison is gone from the guided form and the library tab. The workflow still compares when a free question or the CLI asks for it; the saved comparison run stays in `data/runs/` for the D13 test.
- **Runway reviews:** person, era and period reports search the tier-1/2 press for reviews in the first round (`SearchTask.press_queries`). The seasons the sources name are listed in the extraction prompt, so more collections are described.
- **Tenure checks on collections (D4):** a collection the tenure data gives to another designer is dropped from person, era, period and house reports (found live: a Loewe Spring 2027 review that mentions Anderson; a "Spring 1996" Galliano piece under Dior).
- **Dismissals (D11):** a source saying a dismissed designer "left" is dropped; the seed's sentence and date are used instead, also in the header timeline (found live: "Galliano left Dior in 2011").
- **"Designer's view":** what the designer says about their own work has its own label next to "Critic's view" and "House framing", only when the statement says it is theirs.
- **Live (approved):** Anderson, Galliano, Anderson at Loewe and Dior in the 1990s were refreshed with all of this. Cached calls on 2026-12-08, all runs: 28 OpenAI, 22 Tavily, 18 Serper. 488 tests pass.
- **Still weak:** Dior in the 1990s (one design image, few collection details, a half-empty second page); Galliano's collections rest on tier-3 sources; Margiela and Givenchy are missing from the Galliano report.
- **DECISIONS.md:** updated to v7 at the user's request (D0, D8, D9, D11).

### Ready to share (2026-12-08, user request)
- **Live fixtures without article text:** `tests/fixtures/live_search/` keeps titles, links, scores and only the names, years and season words found in each page. The validator's result is identical for all eight files. `scripts/live_search_capture.py` saves new captures the same way. The old text is still in the git history.
- **"Hide photos (for sharing)"** in the app: no photos on screen or in the PDF.
- Cards for images that could not be fetched no longer run off the page.

## Polish backlog (agreed with the user to do later, 2026-12-03)
Collected from live runs and reviews; none of these blocks a milestone.
- **Report language (user request):** let the user choose the report language (e.g. English / Turkish): claim extraction, AI interpretation, comparison summaries and the template's labels in that language; sources stay as published.
- **A and C themes:** add the user's designs A (Rose Édition) and C (Rose Grid) as theme folders next to `templates/report_b`.
- **Relative dates:** the extractor copied "shown on Friday" from a review; the prompt should ask for absolute dates or none (this also fills Venue · Date more often).
- **Image credits:** de-duplicate by source page (one Vogue gallery appeared 5 times).
- **Long AI paragraphs:** done in the PDF (over 280 characters → 13.5pt instead of 17pt); the prompt still asks for 2–4 sentences, the model sometimes writes more.
- **Tenure-data wording:** rephrase resolver notes for readers ("inferred from seed tenure" → "from curated tenure data").
- **Page flow:** a section that does not fit the rest of a page moves whole to the next page (e.g. images alone on a page); allow long sections to split.
- **Official-site search for old seasons:** house sites keep only recent shows, so the first-round official search finds nothing for old seasons and costs a call.
- **Search variability:** Tavily results vary between runs (Vogue's FW2016 RTW page found in one run, not the next; FW2007 found only tier-3 sources in the golden run).
- **G1/G3 coverage:** a person profile could search each known career house (Margiela, JW Anderson) by name once the first round finds them.

## Open questions
<!-- Anything that blocks or contradicts DECISIONS.md. Resolved outside the repo, then DECISIONS.md is updated. -->
- **Brand scope (resolved 2026-11-30 by user):** MVP stays Dior + Jonathan Anderson (Dublin Pre-Fall 2027) with Loewe per D4; other houses (e.g. Chanel) come later as seed expansions. Code stays brand-agnostic.
- **Galliano wording (resolved 2026-12-02, DECISIONS v5 D11):** exits stated as facts without causes; a dismissal is "dismissed", never softened to "departure". Seed note updated.
- **Publication dates (resolved 2026-12-02, DECISIONS v5 D8):** Tavily basic search returns no `published_date`; D8's date check is about show dates stated in source content (M5), not page publication dates.
- **Official sites as independent publishers (resolved 2026-12-02, DECISIONS v5 D8):** a house site can be one of the two sources, never both; at least one must be independent. Implemented in M4.1 follow-up.
