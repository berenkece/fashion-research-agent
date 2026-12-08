# Fashion Research Agent

A fashion knowledge guide. Ask about a house, a designer, a season, a period or a trend, for example
*"Who is John Galliano?"*, *"What was Dior like in the 1990s?"* or *"Dior FW2007"*. The agent researches the
web and writes a structured, source-backed report about the work: what inspires it, what was made, how it is
read. The career is kept short.

You use it through a Streamlit app. Choose or type a question there, watch the research run, and read the
report on screen in the same design as the PDF. Then download it as a PDF or as Markdown. A command-line
interface does the same from a terminal.

What makes it different from asking a chatbot:

- **Who designed what comes from curated data, not from the model.** Creative-director tenures are a
  hand-checked table with a source per row. "Dior FW2016" resolves to the interim duo Lucie Meier &
  Serge Ruffieux, not Maria Grazia Chiuri, because it is computed per line and per season.
- **Every fact is cited and graded.** A claim is *verified* (two or more tier-1/2 publishers, at least one
  independent of the house), *single source*, *unverified* (tier-3 only) or *conflicting*.
- **Facts and interpretation stay apart.** Critics' views and a house's own framing are labelled.
  The model's own reading is marked "Analysis (AI interpretation)".
- **The report says what it does not know.** Every report has a Gaps & Conflicts section: missing
  evidence, disagreeing sources, uneven evidence between two tenures, and seed data that may be out of date.

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), and Pango for PDF export
(`brew install pango` on macOS; `apt install libpango-1.0-0 libpangoft2-1.0-0` on Debian/Ubuntu).

```bash
uv sync
cp .env.example .env        # then add your keys (see below)
uv run streamlit run app.py # http://localhost:8501
```

The app starts in **library & cache only** mode: saved reports (`data/runs/`) and questions researched
before open instantly and nothing calls a paid API. Switch to **live research** in the sidebar to research
something new.

### Configuration (`.env`)

| Variable | Used for |
|---|---|
| `OPENAI_API_KEY` | Query parsing, claim extraction, analysis, comparison |
| `MODEL_FAST`, `MODEL_SMART` | Model names (none are hard-coded): `FAST` for parsing and claim extraction, `SMART` for analysis and comparison |
| `TAVILY_API_KEY` | Web search (Tavily) |
| `SERPER_API_KEY` | Image search (Serper / Google Images); without it, image search is off and the report says so |
| `CACHE_MODE` | `read_write` (default), `read_only` (cache hits only, never calls an API), `off` |
| `LLM_TEMPERATURE` | Defaults to 0; leave empty for models that reject a temperature |

## Usage

**Streamlit app:** `uv run streamlit run app.py`
- **Guided:** choose a report type (collection, designer, house, house in a period, designer at a house,
  trend), then the house, designer, season and year. The lists come from the tenure data.
  A choice that matches a saved report opens it instantly.
- **Library:** the saved reports.
- **Free question:** live mode only. Questions that are not about fashion are refused without searching.
  A question that asks for a comparison still gets one; only themes with sources on every side are compared.
- **Hide photos (for sharing):** leaves the photos out of the report on screen and of the PDF. The photos belong
  to their publishers, so use it for anything you post in public.
- Downloads: PDF, Markdown, JSON. The *Sources & trace* tab shows the search plan, the sources kept,
  context-only and rejected (with reasons), and coverage.

**Command line:**
```bash
uv run python -m src.cli "Dior Fall/Winter 2007"          # Markdown report
uv run python -m src.cli "Dior FW2016" --pdf              # also writes output/<title>-<date>.pdf
uv run python -m src.cli "Dior FW2011" --trace --show-rejected
uv run python -m src.cli "Who is John Galliano?" --json
```

**Scripts:**
- `scripts/golden_runs.py`: runs the acceptance queries live (uses credits) and saves them to the library.
- `scripts/render_sample_pdfs.py`: renders fictional sample PDFs with no network, for template work.
- `scripts/live_eval.py`, `scripts/live_search_capture.py`: live checks of the parser and of the search layer.

## How it works

```
question ─► query_parser ─► entity_resolver ─► research_planner ─► web_research ─► evidence_validator
             (LLM, or the      (tenure data,       (fixed query        (Tavily)       (tiers, blocklist,
              guided form)      deterministic)      templates)                         season/line/period
                                                                                       checks, coverage)
                                                         ▲                   │
                                                         └── retry ──────────┤ (insufficient, ≤ 2 retries,
                                                                             │  tier-1/2 sites only)
                                                                             ▼
          report_generator ◄─ collection_comparison ◄─ image_research ◄─ fashion_analysis
          (deterministic;      (comparisons only)       (Serper: one      (claims + checks,
           Markdown/PDF/app)                             portrait, then    AI interpretation)
                                                         the collections
                                                         named; D9 checks)
```

- **LangGraph** runs one controlled workflow. Each node catches its own errors into `state.errors`;
  the graph never crashes, and once the question is understood a report is always produced.
- **OpenAI SDK + Pydantic** structured outputs (no LangChain). LLM steps: parse the question
  (`MODEL_FAST`), extract claims bound to source ids (`MODEL_FAST`), write the interpretation and the
  comparison (`MODEL_SMART`). Everything else is deterministic Python.
- **Search through a protocol** (`SearchProvider`, `ImageSearchProvider`), so a vendor can be swapped
  without touching the workflow. All calls are cached in SQLite (`data/cache.sqlite`, gitignored).
- **PDF:** a Jinja2 template (`templates/report_b/`) rendered by WeasyPrint. The layout follows the content:
  blocks appear only when there is content for them, and sections with nothing found are left out.
  Fonts are bundled OFL Google Fonts (`static/fonts/`). Images are fetched in memory only while
  rendering; nothing is stored.

### Project layout

```
app.py                  Streamlit app
src/agents/             parser, planner, researcher, validator, claims, analyst, comparison, images, report
src/graph/              LangGraph state and workflow
src/models/             Pydantic models (query, collection/claim/source, research, analysis, report)
src/resolvers/          deterministic tenure resolver
src/reports/            report specs (per intent), header data, HTML/PDF rendering
src/tools/              search providers, image search, cache
src/ui/                 guided form, report library, app view helpers
config/                 source tiers and blocklist, content rules
data/seed/              curated houses, designers, lines and tenures (each row sourced)
data/runs/              saved reports (the app's library, golden runs)
templates/report_b/     report design B (HTML + CSS)
static/fonts/           bundled fonts (OFL), shared by the PDF and the app
docs/                   brief, decisions, progress, design references
```

## Key decisions (summary of `docs/DECISIONS.md`)

| | Decision |
|---|---|
| D0 | A fashion knowledge guide; report types are pluggable (one `ReportSpec` per intent). |
| D1 | Shows after the reference date are *announced*, not shown: no looks or reviews are invented. |
| D2/D3 | Tavily for text, Serper for images, both behind protocols. OpenAI SDK, models from env. |
| D4 | Tenures come from the seed (per line, sourced, deterministic) and are never decided by the LLM. Web disagreement is flagged, and the seed is never edited by the agent. |
| D5/D6 | Duos, per-line tenures, season normalisation (FW = AW = Fall/Winter; "Fall 2027" is ambiguous). Explicit resolver outcomes. |
| D7 | One LangGraph workflow, no autonomous agents. Errors are collected and nothing crashes. |
| D8 | Source tiers. Status rules: two independent tier-1/2 sources for *verified*, and a house's own site can be only one of them. Sources must match the target season, line and period. Forums and social media are blocked. |
| D9 | An image is verified only if its page is tier 1/2 and names the brand and season. Only URLs are stored; images are fetched in memory only while a PDF is made. |
| D10 | SQLite cache; the demo runs from the cache and the library. |
| D11 | The report is about the work (inspirations, design, collections, how it is read); the career is kept short. Opinions are labelled critic's, house's or designer's. Sections per intent, Gaps & Conflicts always present, citations on facts, AI interpretation labelled. Career exits are stated as facts with no causes ("Dior dismissed Galliano on 1 March 2011"). Sources are paraphrased, not quoted. |
| D12 | Tests never touch the network: the LLM and search are faked. |

## Tests

```bash
uv run ruff check . && uv run pytest
```

The tests run with no network: fake LLM and search, MockTransport for HTTP. Web claims in the tests are
about a fictional house (`tests/fixtures/maison_test.json`) on `.invalid` domains. Real houses appear only
through seed facts and through captured live search results (`tests/fixtures/live_search/`, titles and links
only: the article text is removed). The golden runs
in `data/runs/` are checked offline in `tests/test_m9_golden.py`.

## Limits and next steps

- The seed covers Dior (womenswear, couture, menswear, pre-collections) and Loewe from Jonathan Anderson
  onward. Other houses work, but their designers are not inferred until they are added to the seed.
- Search results vary between runs and depend on what the search index holds.
- Planned polish (see `docs/PROGRESS.md`, "Polish backlog"): choice of report language, the A and C
  designs as themes, absolute dates instead of "on Friday", fewer repeated image credits, smoother page flow.

## Licences

Bundled fonts (Barlow, Barlow Condensed, Instrument Serif) are under the SIL Open Font License; the licence
files sit next to each family in `static/fonts/`.
