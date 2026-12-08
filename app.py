"""Fashion Research Agent — Streamlit app (M8).

    uv run streamlit run app.py

Three ways in: a guided form (structured, no LLM parsing), the library of ready
reports, and a free question (live mode only, with a fashion-only scope check).
The default mode is "library & cache only": nothing calls a paid API until the
user switches to live research. Reports are shown in the PDF's design B and can
be downloaded as PDF, Markdown or JSON.
"""

from datetime import date

import streamlit as st
from dotenv import load_dotenv

from src.agents.query_parser import OUT_OF_SCOPE
from src.agents.report_generator import render_markdown
from src.graph.state import ResearchState
from src.graph.workflow import default_deps, stream_research
from src.models.query import ResearchIntent, ResearchQuery
from src.models.report import ResearchReport
from src.reports.header import INTENT_LABEL
from src.reports.pdf import render_html, without_photos, write_pdf
from src.resolvers.entity_resolver import EntityResolver
from src.ui.forms import (
    LINES,
    REPORT_TYPES,
    SEASONS,
    FormResult,
    build_query,
    form_options,
)
from src.ui.library import find_entry, load_entries, save_entry
from src.ui.view import STEP_LABELS, key_status, missed_cache, step_summary

OTHER = "Other…"
CACHE_ONLY = "Library & cache only — no API calls"
LIVE = "Live research — uses API credits"

STYLE = """
<style>
h1, h2, h3 { text-transform: uppercase; letter-spacing: -0.005em; }
h1 { font-weight: 900 !important; }
.fra-masthead { border-top: 4px solid #111; border-bottom: 1px solid #111; padding: 6px 0; margin-bottom: 4px;
  font-weight: 700; font-size: 0.78rem; letter-spacing: 0.14em; text-transform: uppercase; }
.fra-eyebrow { font-weight: 600; font-size: 0.78rem; letter-spacing: 0.14em; text-transform: uppercase; color: #555; }
.fra-accent { color: #d1006b; }
</style>
"""


@st.cache_resource
def resolver() -> EntityResolver:
    return EntityResolver()


@st.cache_data(show_spinner="Preparing the PDF…")
def pdf_bytes(report_json: str) -> bytes:
    """Write the PDF (images are fetched in memory only, D9 v6) and return its bytes."""
    return write_pdf(ResearchReport.model_validate_json(report_json)).read_bytes()


def main() -> None:
    load_dotenv()
    st.set_page_config(page_title="Fashion Research Agent", layout="wide")
    st.markdown(STYLE, unsafe_allow_html=True)
    live, as_of = sidebar()

    st.markdown('<div class="fra-masthead">FRA — Fashion Research Agent</div>', unsafe_allow_html=True)
    st.title("Research a house, a designer, a season")
    guided, library, free = st.tabs(["Guided", "Library", "Free question"])
    with guided:
        guided_tab(live, as_of)
    with library:
        library_tab()
    with free:
        free_tab(live, as_of)
    show_current()


# ---------------------------------------------------------------------- sidebar


def sidebar() -> tuple[bool, date]:
    with st.sidebar:
        st.markdown('<div class="fra-masthead">Settings</div>', unsafe_allow_html=True)
        mode = st.radio("Mode", [CACHE_ONLY, LIVE], index=0,
                        help="Library & cache only never calls a paid API: saved reports and questions researched "
                             "before open instantly. Live research searches the web and uses OpenAI, Tavily and "
                             "Serper credits.")
        live = mode == LIVE
        if live:
            st.warning("Live research uses API credits: about 2–3 OpenAI calls, up to ~10 searches and 1–3 image "
                       "searches per report.")
            for label, present in key_status().items():
                st.markdown(f"{'✓' if present else '✗'} {label} key {'set' if present else 'missing'}")
        as_of = st.date_input("As of", value=date.today(),
                              help="Reference date: what counts as “this season”, and whether a show has happened.")
        history = st.session_state.get("history", [])
        if history:
            st.markdown('<div class="fra-eyebrow">This session</div>', unsafe_allow_html=True)
            for index, item in enumerate(reversed(history)):
                if st.button(item["label"], key=f"history-{index}", width="stretch"):
                    st.session_state.current = item
    return live, as_of


# ------------------------------------------------------------------------ tabs


def guided_tab(live: bool, as_of: date) -> None:
    options = form_options(resolver(), as_of)
    report_type = st.selectbox("Report type", list(REPORT_TYPES))
    fields: dict = {}
    if report_type in ("Collection", "House", "House in a period", "Designer at a house"):
        fields["house"] = pick(st, "House", options.houses, key="house")
    if report_type == "Designer":
        fields["designer"] = pick(st, "Designer", options.designers, key="designer")
    if report_type == "Designer at a house":
        fields["designer"] = pick(st, "Designer", options.designers_by_house.get(fields["house"], options.designers),
                                  key="era-designer")
    if report_type == "Collection":
        left, middle, right = st.columns(3)
        fields["season"] = left.selectbox("Season", list(SEASONS))
        fields["year"] = int(middle.number_input("Year", min_value=1900, max_value=as_of.year + 2, value=as_of.year))
        fields["line"] = right.selectbox("Line", list(LINES))
    if report_type == "House in a period":
        left, right = st.columns(2)
        fields["year_from"] = int(left.number_input("From", min_value=1900, max_value=as_of.year, value=1990))
        fields["year_to"] = int(right.number_input("To", min_value=1900, max_value=as_of.year + 2, value=1999))
    if report_type == "Trend":
        fields["topic"] = st.text_input("Topic", placeholder="e.g. Luxury fashion trends")
        fields["this_season"] = st.checkbox("This season", value=True)

    result = build_query(report_type, as_of, options, **fields)
    for warning in result.warnings:
        st.caption(f"Note: {warning}")
    entries = load_entries()
    entry = find_entry(result.query, entries) if result.query else None
    if entry:
        st.success(f"Ready in the library (saved {entry.saved_at:%d.%m.%Y}) — opens instantly, no API calls.")
    if st.button("Open report" if entry and not live else "Research", type="primary", key="guided-run"):
        if result.errors:
            for error in result.errors:
                st.error(error)
        elif entry and not live:
            open_report(entry.label, entry.report, query=entry.query, source="library")
        else:
            run(result, live, as_of)


def library_tab() -> None:
    # Comparisons are not offered in the app (user, 2026-12-08); their saved runs stay for the tests.
    entries = [e for e in load_entries() if e.query.intent != ResearchIntent.COMPARISON]
    if not entries:
        st.info("No saved reports yet. Run a live report and press “Save to library”.")
        return
    for index, entry in enumerate(entries):
        left, middle, right = st.columns([5, 2, 1])
        left.markdown(f"**{entry.label}**  \n{INTENT_LABEL[entry.query.intent]}")
        middle.caption(f"Saved {entry.saved_at:%d.%m.%Y}")
        if right.button("Open", key=f"library-{index}"):
            open_report(entry.label, entry.report, query=entry.query, source="library")


def free_tab(live: bool, as_of: date) -> None:
    question = st.text_area("Your question", placeholder="e.g. What was Dior like in the 1990s?")
    if not live:
        st.info("Free questions are researched live. Switch to “Live research” in the sidebar to ask one; "
                "fashion questions only.")
    if st.button("Research", type="primary", key="free-run", disabled=not live or not question.strip()):
        run(FormResult(query=None, label=question.strip()), live, as_of)


# --------------------------------------------------------------------- running


def run(form: FormResult, live: bool, as_of: date) -> None:
    final: ResearchState | None = None
    with st.status(f"Researching: {form.label}", expanded=True) as status:
        deps = default_deps(mode="read_write" if live else "read_only")
        for node, _, state in stream_research(form.label, as_of=as_of, deps=deps, query=form.query):
            st.write(f"**{STEP_LABELS.get(node, node)}** — {step_summary(node, state)}")
            final = state
        status.update(label=f"Finished: {form.label}", state="complete", expanded=False)
    if final is None:
        return
    if any(error == OUT_OF_SCOPE for error in final.errors):
        st.warning("This agent answers fashion research questions only (houses, designers, collections, seasons, "
                   "fashion history, trends). Nothing was searched.")
        return
    if not live and missed_cache(final):
        st.warning("This question has not been researched before, so it is not in the cache. Switch to "
                   "“Live research” to research it (uses API credits).")
        return
    if final.report is None:
        st.error("The question could not be read: " + "; ".join(final.errors))
        return
    open_report(form.label, final.report, query=final.query, state=final, source="live" if live else "cache")


def open_report(label: str, report: ResearchReport, *, query: ResearchQuery | None, source: str,
                state: ResearchState | None = None) -> None:
    item = {"label": label, "report": report, "query": query, "state": state, "source": source}
    st.session_state.current = item
    history = st.session_state.setdefault("history", [])
    if not history or history[-1]["label"] != label:
        history.append(item)


# --------------------------------------------------------------------- results


def show_current() -> None:
    item = st.session_state.get("current")
    if not item:
        return
    report: ResearchReport = item["report"]
    st.divider()
    st.markdown(f'<div class="fra-eyebrow">{INTENT_LABEL[report.intent]} · from the {item["source"]}</div>',
                unsafe_allow_html=True)
    st.header(report.title)
    hide = st.checkbox("Hide photos (for sharing)", key="hide-photos",
                       help="The photos belong to their publishers. Use this for screenshots, videos and PDFs you "
                            "post in public; the text and the references stay.")
    shown = without_photos(report) if hide else report
    downloads(item, shown)
    report_tab, trace_tab = st.tabs(["Report", "Sources & trace"])
    with report_tab:
        # Safe to embed: every text in the report HTML is escaped by the template (Jinja autoescape);
        # the only script is our image fallback, and links are http(s) pages of verified images.
        st.iframe(render_html(shown, screen=True), height=1500)
    with trace_tab:
        trace(item.get("state"), report)


def downloads(item: dict, shown: ResearchReport) -> None:
    """The PDF is what is on screen (`shown`); Markdown and JSON hold image links only, so they keep them."""
    report: ResearchReport = item["report"]
    slug = "".join(c if c.isalnum() else "-" for c in report.title.casefold()).strip("-")[:60] or "report"
    columns = st.columns(4)
    if columns[0].button("Prepare PDF", key="pdf-prepare"):
        st.session_state.pdf_ready = shown.model_dump_json()
    if st.session_state.get("pdf_ready") == shown.model_dump_json():
        columns[0].download_button("Download PDF", pdf_bytes(st.session_state.pdf_ready), file_name=f"{slug}.pdf",
                                   mime="application/pdf")
    columns[1].download_button("Markdown", render_markdown(report), file_name=f"{slug}.md", mime="text/markdown")
    columns[2].download_button("JSON", report.model_dump_json(indent=2), file_name=f"{slug}.json",
                               mime="application/json")
    if item["source"] == "live" and item.get("query") is not None and columns[3].button("Save to library"):
        path = save_entry(item["query"], report)
        st.success(f"Saved to the library: {path.name}")


def trace(state: ResearchState | None, report: ResearchReport) -> None:
    if state is None:
        st.info("Opened from the library: the research trace is not stored, only the report and its sources.")
    else:
        if state.plan:
            st.subheader("Plan")
            for task in state.plan.tasks:
                st.markdown(f"**{task.task_id}** {task.description}")
                for number, queries in enumerate(task.query_rounds):
                    st.caption(("search" if number == 0 else f"retry {number}") + ": " + " | ".join(queries))
        st.subheader("Sources")
        st.dataframe([
            {"id": e.source.source_id, "tier": e.source.tier, "publisher": e.source.publisher,
             "status": ", ".join(f"{t}: {s.replace('_', ' ')}" for t, s in e.status_by_task.items()),
             "title": e.source.title, "url": e.source.url}
            for e in state.evidence
        ], width="stretch", hide_index=True)
        if state.rejected:
            with st.expander(f"Rejected results ({len(state.rejected)})"):
                st.dataframe([{"url": r.url, "reason": r.reason} for r in state.rejected],
                             width="stretch", hide_index=True)
        for coverage in state.coverage:
            st.caption(f"{coverage.task_id}: {coverage.note}")
    unverified = [image for image in report.images if image.verification_status == "unverified"]
    if unverified:
        with st.expander(f"Unverified images ({len(unverified)}) — not shown in the report (D9)"):
            for image in unverified:
                st.markdown(f"[{image.caption}]({image.source_url}) — {image.verification_reason}")
    if report.errors:
        with st.expander(f"Errors ({len(report.errors)})"):
            for error in report.errors:
                st.code(error)


def pick(container, label: str, choices: list[str], key: str) -> str | None:
    """A select box from the seed, plus "Other…" with a text field for a house or designer not in it."""
    choice = container.selectbox(label, [*choices, OTHER], key=key)
    if choice == OTHER:
        return container.text_input(f"{label} name", key=f"{key}-other") or None
    return choice


main()
