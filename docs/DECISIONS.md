# Fashion Research Agent — Implementation Decisions (v7, 2026-12-08)

This file locks the decisions for the MVP weekend (28–29 Nov 2026).
It refines `docs/BRIEF.md`. **If the two conflict, this file wins.**
Changing a decision: propose it under "Open questions" in `docs/PROGRESS.md`; don't change it silently.

**v7 changes (2026-12-08):** reports are about the work, not the career. D8 — disagreeing sources on any fact, collections checked against tenure data, press reviews searched first. D9 — one portrait or house image, then design images. D11 — new sections, short career, "Designer's view", only shared themes compared, no comparison in the app.

**v6 changes (2026-12-03):** D9 — images may be fetched in memory only while rendering a PDF; PDFs go to a gitignored `output/`.

**v5 changes (2026-12-02):** D8 — official house sites, season/line/period evidence checks (from M4.1). D11 — career-exit wording rule (Galliano: "dismissed", no cause).

---

## D0 — What the product is

A **fashion knowledge guide**: the user asks a question and gets a structured, source-backed report. Collections are one kind of question, not the only one.
Examples it must answer:
- "Who is John Galliano?" → person profile
- "What was Dior like in the 1990s?" / "Dior under Raf Simons" → brand-in-a-period overview
- "Dior FW2007" → collection report
- "Galliano Dior vs Anderson Dior" → comparison (only when the question asks for one; the app does not offer it, D11)
- "Luxury trends this season" → general topic

New report types will be added later, so **report types are pluggable** (see D6, D11).

## D1 — Demo scope & the Dublin show

- Dior Pre-Fall 2027 is shown at Trinity College Dublin on **4 Dec 2026** — after the MVP. At demo time the collection is **announced, not shown**: no looks, no reviews.
- The agent must handle this state: `Collection.status = "announced" | "shown"`. For an announced collection the report covers announcement, venue, date, context and the director's Dior work so far — and says clearly that looks/reviews don't exist yet.
- Outlets name it both "Pre-Fall 2027" and "Fall 2027". This is a real naming conflict and a good demo of conflict detection (see D5 season normalization).
- After 4 Dec, re-running the same query should produce a full collection report with no code change.

## D2 — Search providers (modular)

- `SearchProvider` protocol in `src/tools/web_search.py`: `search(query, max_results) -> list[SearchResult]`.
- **Text research: Tavily** (returns extracted page content, built for LLM agents).
- **Images: Serper (Google Images)** — returns `imageUrl` + source page `link` + `title`, which maps 1:1 to `ImageReference`.
- If `SERPER_API_KEY` is missing, image search is disabled and the report says so (graceful degradation, no crash).
- Workflow code only depends on the protocol, never on a vendor SDK.

## D3 — LLM

- Use the **OpenAI Python SDK directly** with LangGraph. **No LangChain.**
- Structured outputs: parse straight into Pydantic models with the SDK's structured-output/parse helper (check current SDK docs for the exact method).
- Two env-configured models: `MODEL_FAST` (parser, claim extraction) and `MODEL_SMART` (analysis, comparison, report). No model names hardcoded.
- Low temperature for parsing/extraction.

## D4 — Seed knowledge is the source of truth for tenures

- `data/seed/brands.json`, `data/seed/directors.json`, `data/seed/tenures.json` — hand-curated, **every row has a `source_url`**.
- MVP coverage: **full Dior womenswear + couture history (1946 →), Dior menswear (Dior Homme, 2000 →), Loewe from Anderson onward.** Not a full collection archive, only tenures.
- **Tenures are per line.** RTW, couture and menswear can have different designers in the same season (e.g. Dior FW2012: RTW by Bill Gaytten, couture by Raf Simons; Dior menswear was led separately until 2025).
- `first_collection` / `last_collection` are structured `SeasonRef {season_type, year}` objects, not strings.
- **Invariant (tested):** for a given brand + line, every season resolves to at most one tenure. No shared boundary seasons.
- **Nothing is hardcoded.** Any combination must come from data: one director for all lines, different directors per line, lines opening or closing, a house losing couture status, a director returning later. "Sole creative director" is derived (one tenure covers every active line), never a flag.
- **Lines have their own lifespan:** `data/seed/brand_lines.json` → `BrandLine {brand_id, line, active_from, active_to | None, note, source_url}`. Example: Loewe has no haute couture line (remove `couture` from Loewe tenures); Dior menswear became an in-house line in the early 2000s.
- **Seed freshness:** seed files carry `last_verified` (date). If web research finds an appointment or departure newer than the seed, the report flags "seed may be out of date" under Gaps & Conflicts. Seed is never auto-edited by the agent.
- Each row's `source_url` must state that row's dates (person page or press article, not a generic brand page). Wikipedia is acceptable for pre-1996 rows; 1996+ rows prefer a tier-1/2 press source.
- Tenure resolution is **deterministic Python**, never the LLM.
- Web research never overwrites seed data. A disagreement is flagged as a conflict in the report.

Seed rows to create (each one verified with a source before commit):

| Brand | Director(s) | Role | Lines | Notes |
|---|---|---|---|---|
| Dior | Christian Dior | founder / creative_director | womenswear, couture | 1946/47 → 1957 |
| Dior | Yves Saint Laurent | creative_director | womenswear, couture | 1957–1960 |
| Dior | Marc Bohan | creative_director | womenswear, couture | 1960/61–1989 |
| Dior | Gianfranco Ferré | creative_director | womenswear, couture | 1989–1996 |
| Dior | John Galliano | creative_director | womenswear, couture | 1996 → dismissed 1 Mar 2011 |
| Dior | Bill Gaytten | interim | womenswear, couture | 2011–2012 |
| Dior | Raf Simons | creative_director | womenswear, couture | 2012–2015 |
| Dior | Lucie Meier + Serge Ruffieux | interim (duo) | womenswear, couture | late 2015–2016 |
| Dior | Maria Grazia Chiuri | creative_director | womenswear, couture | 2016–2025 |
| Dior | Jonathan Anderson | creative_director | menswear, womenswear, couture | 2025– (first to lead all lines) |
| Dior | Hedi Slimane | creative_director | menswear | 2000–2007 |
| Dior | Kris Van Assche | creative_director | menswear | 2007–2018 |
| Dior | Kim Jones | creative_director | menswear | 2018–2025 |
| Loewe | Jonathan Anderson | creative_director | all | 2013 → Mar 2025 |
| Loewe | Jack McCollough + Lazaro Hernandez | creative_director (duo) | all | from 7 Apr 2025; debut SS26 |

## D5 — Data model (changes vs brief)

**BrandTenure**
- `director_ids: list[str]` — **duos exist** (Meier+Ruffieux, McCollough+Hernandez).
- `role: creative_director | interim | studio`
- `lines: list[Line]`
- `start_date`, `end_date | None` (appointment dates)
- `first_collection`, `last_collection` (season refs) — **resolution uses collections, not appointment dates.** Example: Chiuri was appointed in 2016, but Dior FW2016 was by the interim duo.
- `source_url`

**Collection**
- `director_ids: list[str]`
- `line: womenswear_rtw | menswear | couture | pre_collection`
- `season_type: SS | FW | PRE_FALL | RESORT | COUTURE_SS | COUTURE_FW`
- `season_year: int`, `show_date: date | None` (separate, as in brief)
- `location: str | None`, `status: announced | shown`, `aliases: list[str]`

**Season normalization** (`src/utils/seasons.py`, pure function + tests)
- Fall/Winter = FW = AW = Autumn/Winter; Cruise = Resort; Spring/Summer = SS.
- "Fall 2027" on its own is **ambiguous** (Pre-Fall vs FW) → return all candidates plus an ambiguity flag. Never guess silently.

**Source**: add `tier: 1 | 2 | 3` (D8) and `retrieved_at`.

**Claim** (new — this is how facts and interpretation are kept apart)
- `text`, `kind: fact | interpretation`, `source_ids: list[str]`
- `status: verified | single_source | conflicting | unverified`

**ImageReference**: add `verification_status: verified | unverified` and `verification_reason: str`.

## D6 — Query schema

```
ResearchQuery
  raw_query: str
  intent: collection | brand_overview | brand_period | person_profile | brand_director_era | comparison | general_topic
  targets: list[ResearchTarget]   # 1 = single, 2+ = comparison, 0 = general
  topic: str | None               # for general_topic
  comparison_axes: list[str]      # default = brief §2.4 dimensions
  as_of_date: date                # makes "this season" resolvable

ResearchTarget
  brand, director, season_type, season_year, line, collection_name   # all optional
  year_from: int | None, year_to: int | None   # "Dior in the 1990s" → 1990–1999
  resolved_director_ids: list[str]
  resolution_notes: list[str]     # "director inferred from tenure table", "conflict: ..."
```

Parsing pipeline: **LLM extraction → deterministic normalizer → tenure resolver**.
- Dior + FW2007 → infer Galliano and note "inferred".
- Dior + Galliano + FW2020 → conflict: report the conflict, don't "fix" it silently.
- **Resolver outcomes are explicit:** `resolved | ambiguous | conflict | line_not_active | unknown_in_seed`. "The line didn't exist then" and "we don't know who led it" must never look the same.
- **Generality tests use a fictional brand fixture** (`tests/fixtures/maison_test.json`) so future-style scenarios can be tested without inventing facts about real houses: one director for all lines → couture line closes → a new director for menswear + couture → the first director returns.
- **No line given** (e.g. "Dior FW2007") → resolve `womenswear_rtw` by default and add a resolution note naming who led the other lines that season, if different.
- **Period queries** resolve every line and the report groups the answer by line, then by tenure.
- Dior + 1990–1999 → the period spans **two tenures** (Ferré, then Galliano). The resolver returns both with their year ranges; the report is split by director, never blended.

**Pluggable intents:** each intent maps to a `ReportSpec` in `src/reports/registry.py` (which sections, which research tasks). Adding a new report type = adding one spec + its section templates, no graph changes.

## D7 — LangGraph workflow

```
query_parser → entity_resolver → research_planner → web_research → evidence_validator
   evidence_validator --(insufficient AND retries < 2)--> web_research
   evidence_validator --> fashion_analysis
   fashion_analysis --> image_research
   image_research --(intent == comparison)--> collection_comparison --> report_generator
   image_research --> report_generator
```

- `entity_resolver` is a **new node** (deterministic, uses seed data).
- Comparison: `web_research` loops over `targets` sequentially. **No `Send`/fan-out in the MVP.**
- Errors go into `state.errors`; a node never crashes the graph. The report shows what failed.
- One controlled workflow. No autonomous multi-agent setup.

## D8 — Evidence validation

Deterministic (Python):
- Tenure consistency against seed data.
- Date consistency across sources (different show dates → `conflicting`). These are **show dates stated in source content** (extracted in M5), not page publication dates.
- **Other facts (v7):** when sources give different dates, numbers or names for the same fact, the claim is `conflicting` and both versions are listed under Gaps & Conflicts. The other version counts only if it really appears in the text of the source said to state it.
- **Collections (v7):** in person, era, period and house reports, a collection that the tenure data gives to another designer is dropped. Collection reports flag a conflict instead (D4).
- Source tier from `config/source_tiers.yaml`:
  - Tier 1: official brand sites, Vogue / Vogue Runway, WWD, Business of Fashion, NYT, Reuters, AP
  - Tier 2: Dazed, i-D, Harper's Bazaar, ELLE, The Guardian, FashionUnited, Hypebeast, Wallpaper*
  - Tier 3: everything else
- Status rules: ≥2 independent tier-1/2 sources → `verified`; 1 → `single_source`; tier-3 only → `unverified`.

**Official house sites** (a brand's `official_domains` in the seed, e.g. dior.com, galeriedior.com):
- **Looked up first for facts** — dates, venues, collection names, appointments. Round 1 of the research plan includes the house's official domains.
- **Can be one of the two sources for `verified`, never both.** A claim is `verified` only if at least one of its sources is an independent publisher (not the house itself). House site alone → `single_source`.
- **House interpretation is labelled as such.** Claims like "the collection redefined…" taken from a house site are marked as the house's own framing in the report, not as independent analysis.
- Houses omit unflattering events, so a fact missing from the official site is not evidence that it didn't happen.

**Runway reviews (v7):** person, era and period reports also search the tier-1/2 press for runway reviews in round 1, because reviews name and describe the collections.

**Evidence must match the target** (M4.1):
- Collection tasks: a source counts toward coverage only if its URL or title names the target season, year and line. A different season/line → rejected. No season stated → kept as context, not counted.
- Brand aliases are line-aware (data, not code): e.g. "Dior Homme" / "Dior Men" match only menswear tasks.
- Period tasks: a source counts only if it names a year or decade in the range; otherwise it is `background`, not counted.
- Blocked platforms (Pinterest, YouTube, social) are matched by domain label (all country domains) and excluded at search time. Retry rounds search only tier-1/2 domains plus the house's official domains.

LLM (MODEL_FAST): pull claims out of source text. **Each claim must be bound to the source_id it came from.** A claim with no source is dropped or marked `interpretation`.

## D9 — Images

- Verified only if (a) the source page domain is tier 1/2 **and** (b) the source page title/content mentions the brand **and** the season/year (after normalization).
- Otherwise `unverified`: shown in a separate collapsed section, or hidden.
- **What the images show (v7):** person, era, period and house reports have one identity image first (the person or the house). The rest show the work: the collections the report's sources name, then the designer's or the house's runway. So `image_research` runs after `fashion_analysis`. Collection and topic reports are unchanged.
- **Store URLs only. Never download images or commit them to the repo.**
- **PDF export (v6):** to embed images in a PDF, images are fetched **in memory only while the PDF is rendered**. They are never written to disk or the repo. PDFs are written to `output/`, which is gitignored.
- Streamlit: show a thumbnail via URL; if hotlinking fails, fall back to a link card.

## D10 — Cache & demo reliability

- SQLite cache (`data/cache.sqlite`, gitignored) for search and LLM calls, keyed by request hash.
- `CACHE_MODE = read_write | read_only | off`. The demo runs in `read_only` with pre-warmed cache.
- Golden runs for the acceptance tests saved as JSON in `data/runs/`.

## D11 — Report

- `ResearchReport` Pydantic model → rendered to Markdown and to Streamlit.
- **The report is about the work, not the career (v7):** what inspires it, what was made, how it is read and where it stands in fashion. A search engine already lists a career.
- Sections depend on the intent (`ReportSpec`). Brief §3 is the **collection** template. Others (each also has Images after its first section):
  - `person_profile`: Overview · Inspirations & point of view · Design signature · Key collections · Perspectives · Influence & legacy · Career in brief (at most three sourced statements, plus tenure data and any conflicting claims) · Gaps & Conflicts · References
  - `brand_period` / `brand_director_era`: Period overview · Inspirations & point of view · Design language of the period · Key collections · Perspectives · Industry context · Who led the house (split by tenure, kept short) · Gaps & Conflicts · References
  - `brand_overview`: Founding & history · House codes · Current direction · Perspectives · Creative-director timeline · Gaps & Conflicts · References
  - `general_topic`: Summary · Key themes (each with evidence) · Examples · Gaps & Conflicts · References
- **For people: professional, publicly documented career facts only.**
- **Career exits are stated as facts, without causes.** Use the accurate verb and the date, nothing more:
  - Dismissed by the house → "dismissed". Example: *"Dior dismissed Galliano on 1 March 2011, days before the FW2011 show [S1]."*
  - Left by choice / by mutual agreement → "left" / "departure". Example: *"Galliano left Maison Margiela in December 2024 [S2]."*
  - **No reasons, allegations, legal proceedings, quotes or video content**, even if sources discuss them. Never soften a dismissal into a "departure". If a source does, the claim is dropped and the tenure data's sentence is used (v7).
- **Whose view it is (v7):** an opinion is labelled "Critic's view", "House framing" or "Designer's view" (what the designer says about their own work, paraphrased).
- Additions for all types:
  - **"Gaps & Conflicts"** section is always present.
  - Fact sentences carry citation markers `[S1]`. Interpretation sections are labeled **"Analysis (AI interpretation)"**.
  - Comparison section only when `intent == comparison`. Only themes with sourced material on every side are compared; the others are named once under Gaps & Conflicts, without naming a side (v7).
  - The app's guided form and library do not offer comparisons. A free question or the CLI can still ask for one (v7).
  - If evidence is uneven (e.g. Anderson's Dior era is ~1.5 years vs Galliano's ~15), the report says so.
- Paraphrase sources. No long verbatim quotes from articles.

## D12 — Tooling

- Python 3.12, `uv`, `pytest`, `ruff`.
- **Tests never hit the network.** LLM and search are mocked with fixtures. A separate `scripts/live_eval.py` runs real queries by hand.
- `.env.example`: `OPENAI_API_KEY`, `TAVILY_API_KEY`, `SERPER_API_KEY`, `MODEL_FAST`, `MODEL_SMART`, `CACHE_MODE`.
- **Claude Code never commits or pushes.** At the end of a milestone it presents a review report; the user reviews and commits.

## D13 — Acceptance tests (brief §9 + history edge cases)

| # | Query | Must |
|---|---|---|
| 1 | Dior Fall/Winter 2007 | Single collection report, Galliano inferred from tenure |
| 2 | Jonathan Anderson at Loewe | Era report for 2013–2025 |
| 3 | Dior + John Galliano + FW2007 | Historically grounded report, consistent |
| 4 | Galliano Dior vs Anderson Dior | Comparison, uneven-evidence note |
| 5 | Luxury fashion trends this season | General report, "this season" resolved from `as_of_date` |
| E1 | Dior FW2016 | Interim duo (Meier+Ruffieux), **not** Chiuri |
| E2 | Dior FW2011 | States that Dior dismissed Galliano days before the show (no cause given, D11); not presented as a normal Galliano collection |
| E3 | Dior FW2025 | Chiuri, **not** Anderson |
| E4 | Dior + Galliano + FW2020 | Conflict flagged |
| E5 | Dior Fall 2027 | Ambiguity (Pre-Fall vs FW) flagged; status `announced` |
| G1 | Who is John Galliano? | `person_profile`; career timeline incl. Givenchy → Dior → dismissed (2011, no cause) → Margiela → left (2024) |
| G2 | What was Dior like in the 1990s? | `brand_period`; split into Ferré (to 1996) and Galliano (from 1996) |
| G3 | Who is Jonathan Anderson? | `person_profile`; JW Anderson, Loewe, Dior with correct dates |

E1–E4 and the G2 tenure split are unit tests on the resolver (no network). 1–5, E5 and G1–G3 are golden runs.

## D14 — Milestones

**Saturday — core**
- **M0 Setup (~1h):** uv project, `.gitignore`, `.env.example`, `CLAUDE.md`, docs. (User creates the repo and makes the commits.)
- **M1 Models + query schema (~2h):** all Pydantic models, season normalizer, `ReportSpec` registry stub, tests showing the schema covers every query type in brief §2.1 and D0.
- **M2 Seed + resolver (~1.5h):** seed JSON with sources, `entity_resolver`, tests E1–E4.
- **M3 Query parser (~1.5h):** LLM extraction + normalizer, mocked tests, `live_eval.py` on ~10 queries.
- **M4 Search + cache + graph skeleton (~2h):** providers, cache, graph through `evidence_validator`. CLI: `uv run python -m src.cli "Dior Fall/Winter 2007"` prints resolved target + validated sources.

**Saturday done when:** the M4 CLI command works and all tests pass.

**Sunday — intelligence + UI**
- **M5** fashion_analysis + report_generator for all intents (fact/interpretation split, Gaps & Conflicts)
- **M6** collection_comparison
- **M7** image search + verification
- **M8** Streamlit UI
- **M9** golden runs, README (with decision summary), final commit

**If time runs out, cut in this order:** image verification polish → general_topic quality → comparison polish. **Never cut:** the resolver, citations, Gaps & Conflicts.

## D15 — Review handoff (end of every milestone)

Claude Code does **not** commit. It stops and presents a review report (also written to `docs/PROGRESS.md`):

```
## M<n> — <title>
**Built:** files created/changed, one line each
**How to run:** exact commands
**Tests:** command + result (passed/failed counts)
**Deviations from DECISIONS.md:** none / list
**Open questions:** none / list
**Suggested commit message:** M<n>: <summary>
```

The user reviews, brings it to the planning chat if needed, then commits.