"""PDF export (M7.5): ResearchReport -> HTML (Jinja2 theme) -> PDF (WeasyPrint).

The layout follows the content: the template draws a block only when the report
has content for it, and sections with nothing found are left out (they are listed
under Gaps & Conflicts). Long sections flow onto the next page.

Images (D9 v6): verified images are fetched in memory only while the PDF is
rendered; nothing is written to disk or the repo. An image that cannot be
fetched becomes a link card. PDFs go to the gitignored `output/`.

Fonts are bundled in `static/fonts/` (OFL Google Fonts, loaded with @font-face)
so the PDF looks the same on every machine; the Streamlit app serves the same
files. The only local files a PDF may read are those fonts.
"""

import os
import re
import sys
from collections.abc import Callable
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from src.models.collection import Claim, ImageReference, Source
from src.models.report import ReportHeader, ReportSection, ResearchReport
from src.reports.header import INTENT_LABEL
from src.reports.registry import COMPARISON, GAPS, REFERENCES, VISUAL

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = ROOT / "templates"
STATIC_DIR = ROOT / "static"  # also served by Streamlit (server.enableStaticServing)
FONTS_DIR = STATIC_DIR / "fonts"
BASE_URL = STATIC_DIR.as_uri() + "/"  # relative font URLs resolve against static/
FONT_TYPES = {".ttf": "font/ttf", ".otf": "font/otf", ".woff": "font/woff", ".woff2": "font/woff2"}
OUTPUT_DIR = ROOT / "output"
DEFAULT_THEME = "report_b"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_TIMEOUT = 15.0
USER_AGENT = "FashionResearchAgent/0.1 (research report renderer)"

ImageCache = dict[str, tuple[bytes, str]]  # image URL -> (bytes, mime type), memory only


# ---------------------------------------------------------------------- HTML


def render_html(report: ResearchReport, available_images: set[str] | None = None,
                theme: str = DEFAULT_THEME, generated: date | None = None, screen: bool = False) -> str:
    """The report as HTML. `screen=True` is for a browser (the Streamlit app): fonts are
    embedded as data URIs, images load from their URLs and fall back to a link card (D9)."""
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR / theme), autoescape=select_autoescape(["html", "j2"]))
    template = env.get_template("report.html.j2")
    fonts = embedded_fonts_css() if screen else (FONTS_DIR / "fonts.css").read_text(encoding="utf-8")
    css = fonts + "\n" + resolve_css_variables((TEMPLATES_DIR / theme / "report.css").read_text(encoding="utf-8"))
    if screen:
        css += SCREEN_CSS
        # The browser loads images itself; only http(s) URLs, never another scheme in an <img>.
        available_images = {i.image_url for i in verified(report.images) if i.image_url.startswith(("https://", "http://"))}
    header = report.header or ReportHeader(kind_label=INTENT_LABEL[report.intent], headline=report.title)
    sources = {s.source_id: s for s in [*report.sources, *report.context_sources]}
    sections = page_sections(report, header)
    day = generated or report.as_of_date or date.today()
    return template.render(
        report=report, header=header, css=css, sections=sections,
        references_number=f"{len(sections) + 1:02d}",
        available=available_images or set(),
        verified_images=verified(report.images),
        side_names=[side.headline for side in header.sides] or (report.comparison.sides if report.comparison else []),
        generated=day.strftime("%d · %m · %Y"), date_dots=day.strftime("%d · %m · %Y"),
        hero_size=hero_size, sub_size=sub_size, len=len, css_string=css_string,
        running_title=running_title(report, header),
        publisher=lambda claim: _publisher(claim, sources), screen=screen,
    )


# A4-width page on screen; paged-media rules (page boxes, breaks) simply do not apply in a browser.
SCREEN_CSS = """
html { background: #f3f3f3; }
body { max-width: 210mm; margin: 0 auto; padding: 14mm 16mm 18mm; background: #ffffff; }
.references { margin-top: 18mm; }
.images .link-card a { color: inherit; word-break: break-all; }
"""


@cache
def embedded_fonts_css() -> str:
    """fonts.css with each font file inlined as a data URI, for HTML shown outside the PDF renderer."""
    import base64

    css = (FONTS_DIR / "fonts.css").read_text(encoding="utf-8")

    def inline(match: re.Match) -> str:
        data = (STATIC_DIR / match[1]).read_bytes()
        return f'url("data:font/ttf;base64,{base64.b64encode(data).decode()}")'

    return re.sub(r'url\("([^"]+)"\)', inline, css)


_ROOT_BLOCK = re.compile(r":root\s*\{(?P<body>[^}]*)\}", re.DOTALL)
_VARIABLE = re.compile(r"--(?P<name>[\w-]+)\s*:\s*(?P<value>[^;]+);")


def resolve_css_variables(css: str) -> str:
    """Replace var(--x) with the theme's :root values. Themes stay easy to edit as CSS
    variables, while WeasyPrint gets plain values (it does not resolve var() inside
    font shorthands and page margin boxes)."""
    match = _ROOT_BLOCK.search(css)
    if not match:
        return css
    values = {m["name"]: m["value"].strip() for m in _VARIABLE.finditer(match["body"])}
    body = css[: match.start()] + css[match.end():]
    return re.sub(r"var\(--([\w-]+)\)", lambda m: values.get(m[1], m[0]), body)


def running_title(report: ResearchReport, header: ReportHeader) -> str:
    """Page header after page 1: "DIOR PRE-FALL 2027 — COLLECTION REPORT", kept to one line."""
    if header.sides:
        subject = " vs ".join(side.headline for side in header.sides)
    else:
        subject = " ".join(part for part in (header.headline, header.subtitle) if part)
    text = f"{subject} — {header.kind_label}"
    return text if len(text) <= 64 else text[:61].rstrip() + "…"


def page_sections(report: ResearchReport, header: ReportHeader | None = None) -> list[dict[str, Any]]:
    """The numbered sections the PDF shows, in spec order. Empty ones are left out
    (user decision, M7.5); Gaps & Conflicts is always there (D11); References is its own page.
    Tenure-data lines already drawn as the header's band or timeline are not repeated."""
    drawn = bool(header and (header.tenures or header.timeline))
    items: list[dict[str, Any]] = []
    for raw in report.sections:
        section = _without_seed(raw) if drawn else raw
        title = section.title
        entry: dict[str, Any] | None = None
        if title == REFERENCES:
            continue
        if title == GAPS:
            entry = {"kind": "gaps", "title": GAPS, "ai": False}
        elif title == VISUAL:
            images = verified(report.images)
            if images:
                grid = {1: "n1", 2: "n2", 3: "n3"}.get(len(images), "many")
                entry = {"kind": "images", "title": "Images", "ai": False, "images": images, "grid": grid}
        elif title == COMPARISON:
            if report.comparison and any(c.summary for a in report.comparison.axes for c in a.cells):
                entry = {"kind": "comparison", "title": "Side by side", "ai": True, "wide": True}
        elif not section.is_empty():
            cards = report.intent.value == "general_topic" and title == "Key themes"
            entry = {"kind": "cards" if cards else "claims", "title": title, "ai": _has_analysis(section),
                     "wide": cards}
        if entry is not None:
            entry.setdefault("wide", False)
            entry["section"] = section
            entry["number"] = f"{len(items) + 1:02d}"
            items.append(entry)
    return items


def _without_seed(section: ReportSection) -> ReportSection:
    return section.model_copy(update={
        "claims": [c for c in section.claims if c.origin != "seed"],
        "subsections": [_without_seed(s) for s in section.subsections],
    })


def without_photos(report: ResearchReport) -> ResearchReport:
    """A copy to share in public: the photos belong to their publishers, so the Images section and
    its credits are left out. Text, citations and references stay."""
    return report.model_copy(update={"images": []})


def verified(images: list[ImageReference]) -> list[ImageReference]:
    return [image for image in images if image.verification_status == "verified"]


def hero_size(text: str, columns: int = 1) -> str:
    """Display size class from the longest word: the headline fills the width, never overflows."""
    longest = max((len(word) for word in text.split()), default=1) * columns
    total = len(text)
    for limit, size in ((5, "size-xxl"), (7, "size-xl"), (10, "size-l"), (14, "size-m"), (20, "size-s")):
        if longest <= limit and total <= limit * 3:
            return size
    return "size-xs"


def sub_size(text: str, side: bool = False) -> str:
    """Subtitle size: inline next to the headline, or in the narrower right column."""
    longest = max((len(word) for word in re.split(r"[\s/]+", text) if word), default=1)
    if side:
        return "sub-side-l" if longest <= 6 else "sub-side-m" if longest <= 9 else "sub-side-s"
    return "sub-xl" if longest <= 8 else "sub-l" if longest <= 12 else "sub-m"


def css_string(text: str) -> str:
    """Text for a CSS string value (string-set): no quotes or backslashes to break out."""
    return re.sub(r'["\\\n]', " ", text)


def _has_analysis(section: ReportSection) -> bool:
    return bool(section.analysis) or any(sub.analysis for sub in section.subsections)


def _publisher(claim: Claim, sources: dict[str, Source]) -> str:
    first = claim.source_ids[0] if claim.source_ids else None
    return sources[first].publisher if first in sources else "the house"


# ----------------------------------------------------------------------- PDF


def fetch_images(images: list[ImageReference], client: Any | None = None) -> ImageCache:
    """Download verified images into memory (D9 v6). Failures are skipped silently:
    the template shows a link card instead."""
    import httpx2

    own = client is None
    client = client or httpx2.Client(timeout=IMAGE_TIMEOUT, follow_redirects=True,
                                     headers={"User-Agent": USER_AGENT})
    cache: ImageCache = {}
    try:
        for image in verified(images):
            try:
                response = client.get(image.image_url)
                response.raise_for_status()
            except Exception:  # noqa: BLE001, S112 - a missing image becomes a link card
                continue
            mime = response.headers.get("content-type", "").split(";")[0].strip()
            if mime.startswith("image/") and len(response.content) <= MAX_IMAGE_BYTES:
                cache[image.image_url] = (response.content, mime)
    finally:
        if own:
            client.close()
    return cache


def write_pdf(
    report: ResearchReport,
    path: Path | None = None,
    fetch: Callable[[list[ImageReference]], ImageCache] = fetch_images,
    theme: str = DEFAULT_THEME,
) -> Path:
    """Render the report to a PDF file and return its path."""
    weasyprint = load_weasyprint()
    images = fetch(report.images)
    html = render_html(report, available_images=set(images), theme=theme)

    path = path or default_pdf_path(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    fetcher = _memory_fetcher(weasyprint, images)
    weasyprint.HTML(string=html, url_fetcher=fetcher, base_url=BASE_URL).write_pdf(path)
    return path


def _memory_fetcher(weasyprint, images: ImageCache):
    """A WeasyPrint URL fetcher that serves only the images fetched for this PDF and
    never opens a connection itself (anything else is skipped with a warning)."""
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    class MemoryFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            if url in images:
                data, mime = images[url]
                return URLFetcherResponse(url, body=data, headers={"Content-Type": mime})
            font = bundled_font(url)
            if font is not None:
                return URLFetcherResponse(url, body=font.read_bytes(),
                                          headers={"Content-Type": FONT_TYPES[font.suffix.lower()]})
            raise ValueError(f"not fetched for this PDF: {url}")

    return MemoryFetcher()


def bundled_font(url: str) -> Path | None:
    """The font file a file:// URL points to, only if it is a bundled font under static/fonts/."""
    from urllib.parse import unquote, urlsplit

    parts = urlsplit(url)
    if parts.scheme != "file":
        return None
    path = Path(unquote(parts.path)).resolve()
    if path.suffix.lower() in FONT_TYPES and path.is_file() and path.is_relative_to(FONTS_DIR.resolve()):
        return path
    return None


def default_pdf_path(report: ResearchReport) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", report.title.casefold()).strip("-")[:80] or "report"
    day = (report.as_of_date or date.today()).strftime("%Y%m%d")
    return OUTPUT_DIR / f"{slug}-{day}.pdf"


def load_weasyprint():
    """Import WeasyPrint, pointing macOS at Homebrew's Pango/GLib when needed."""
    if sys.platform == "darwin" and not os.environ.get("DYLD_FALLBACK_LIBRARY_PATH"):
        found = [p for p in ("/opt/homebrew/lib", "/usr/local/lib") if Path(p).is_dir()]
        if found:
            os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = ":".join(found)
    import weasyprint

    return weasyprint
