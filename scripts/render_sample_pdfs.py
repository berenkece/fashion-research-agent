"""Render fictional sample reports to PDF (and page PNGs) for template work. No network, no API calls.

All content is about the fictional Maison Test house (tests/fixtures/maison_test.json) on `.invalid`
domains; images are generated placeholders. Use it to preview a theme after editing
templates/<theme>/report.css or report.html.j2.

    uv run python scripts/render_sample_pdfs.py                 # -> output/samples/
    uv run python scripts/render_sample_pdfs.py --theme report_b --png
"""

import argparse
import io
import os
import re
import sys
import zlib
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MODEL_FAST", "sample-fast")
os.environ.setdefault("MODEL_SMART", "sample-smart")

from PIL import Image, ImageDraw

from src.agents.query_parser import ExtractedTarget, QueryExtraction
from src.graph.workflow import WorkflowDeps, run_research
from src.models.analysis import (
    AnalysisDraft,
    CareerEventDraft,
    ClaimDraft,
    ClaimExtraction,
    InterpretationDraft,
)
from src.models.comparison import AxisDraft, ComparisonDraft, SideDraft
from src.reports.pdf import write_pdf
from src.resolvers.entity_resolver import EntityResolver, load_seed_file
from src.tools.image_search import ImageResult
from src.tools.web_search import SearchResult
from src.utils.source_utils import (
    BlockRules,
    SourceClassifier,
    SourceTierConfig,
    TierEntry,
)

R = EntityResolver(load_seed_file(ROOT / "tests" / "fixtures" / "maison_test.json"))

TIERS = SourceTierConfig(tier_1=[TierEntry(publisher="Press One", domains=["press-one.invalid"])],
                         tier_2=[TierEntry(publisher="Press Two", domains=["press-two.invalid"]),
                                 TierEntry(publisher="Press Three", domains=["press-three.invalid"])],
                         blocked=BlockRules(platforms=["social"]))
def T(**f): return ExtractedTarget(**{**dict.fromkeys(ExtractedTarget.model_fields), **f})
def X(intent, *targets, topic=None, rel=None): return QueryExtraction(in_scope=True, intent=intent, targets=list(targets), topic=topic, comparison_axes=[], relative_time_text=rel)
def D(text, section, ids, kind="fact", designers=(), show_date=None, venue=None, event=None):
    return ClaimDraft(text=text, section=section, kind=kind, source_ids=ids, designers=list(designers), show_date=show_date, venue=venue, credited_designers=[], career_event=event, collection_house=None, collection_season=None, disagreement=None, designers_own_view=False)
def sid(p, pub): return re.search(r"\[(S\d+)\] " + re.escape(pub) + " ", p).group(1)
def cid(p, text): return re.search(r"(C\d+) \[[^\]]*\] \([^)]*\) " + re.escape(text), p).group(1)
def ccid(p, text): return re.search(r"(C\d+) \([^)]*\) " + re.escape(text), p).group(1)

class LLM:
    def __init__(self, ex, claims, analysis=lambda p: [], comparison=lambda p: []):
        self.ex, self.claims, self.analysis, self.comparison = ex, claims, analysis, comparison
    def parse(self, **k):
        s = k["schema"]
        if s is QueryExtraction: return self.ex
        if s is ClaimExtraction: return ClaimExtraction(claims=self.claims(k["user_input"]))
        if s is AnalysisDraft: return AnalysisDraft(paragraphs=self.analysis(k["user_input"]))
        if s is ComparisonDraft: return ComparisonDraft(axes=self.comparison(k["user_input"]))

class Search:
    name = "fake"
    def __init__(self, pages): self.pages = pages
    def search(self, q, max_results=5, include_domains=None, exclude_domains=None):
        return [] if include_domains else self.pages(q)

class Images:
    name = "fake"
    def __init__(self, n): self.n = n
    def search(self, q, max_results=10):
        return [ImageResult(image_url=f"https://img.invalid/{zlib.crc32(q.encode()) % 999}-{i}.jpg", source_url=f"https://press-one.invalid/{i}",
                            title=f"{q.replace(' runway look', '')} look {i}") for i in range(self.n)]

def fake_fetch(images):
    out = {}
    for n, im in enumerate(i for i in images if i.verification_status == "verified"):
        img = Image.new("RGB", (600, 800), (40 + 30 * n, 40, 60))
        d = ImageDraw.Draw(img); d.rectangle([150, 120, 450, 760], fill=(220, 200, 205))
        b = io.BytesIO(); img.save(b, "JPEG"); out[im.image_url] = (b.getvalue(), "image/jpeg")
    return out

def page(url, title, content): return SearchResult(title=title, url=url, content=content, provider="fake")

OUT = ROOT / "output" / "samples"
THEME = "report_b"
PNG = False


def run(name, raw, llm, pages, images=3):
    deps = WorkflowDeps(llm=llm, search=Search(pages), resolver=R, classifier=SourceClassifier(TIERS, brands=R.seed.brands),
                        images=Images(images) if images else None, images_unavailable=None if images else "SERPER_API_KEY is not set")
    state = run_research(raw, as_of=date(2026, 12, 3), deps=deps)
    assert state.report, state.errors
    path = write_pdf(state.report, path=OUT / f"{name}.pdf", fetch=fake_fetch, theme=THEME)
    if PNG:
        import pypdfium2  # dev dependency

        pdf = pypdfium2.PdfDocument(str(path))
        for i in range(len(pdf)):
            pdf[i].render(scale=1.1).to_pil().save(OUT / f"{name}-p{i + 1}.png")
    print(f"{name}: {path}")


def main() -> None:
    global OUT, THEME, PNG
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--theme", default=THEME)
    parser.add_argument("--png", action="store_true", help="also save page PNGs (needs pypdfium2)")
    args = parser.parse_args()
    OUT, THEME, PNG = args.out, args.theme, args.png
    # 1. collection
    FW = [page("https://press-one.invalid/fall-2010/maison-test", "Maison Test Fall 2010 Ready-to-Wear review", "Maison Test Fall 2010 shown in Paris on 3 March 2010."),
          page("https://press-two.invalid/fall-2010/maison-test", "Maison Test Fall 2010", "Maison Test Fall 2010 at the Palais, 3 March 2010."),
          page("https://press-three.invalid/fall-2010/maison-test", "Maison Test Fall/Winter 2010", "Maison Test Fall 2010 review."),
          page("https://www.maison-test.invalid/fall-2010", "Maison Test Fall 2010 show", "The house on Fall 2010.")]
    def fw_claims(p):
        a, b, c, h = (sid(p, x) for x in ("Press One", "Press Two", "Press Three", "Maison Test"))
        return [D("The collection was shown at the Palais de Fixture in Paris on 3 March 2010.", "Collection Overview", [a, b], show_date="2010-03-03", venue="Palais de Fixture, Paris"),
                D("The show had 42 looks, opening with a long grey coat.", "Collection Overview", [a]),
                D("Tailored coats in grey wool and charcoal flannel dominated the line-up.", "Design Language", [a, b, c]),
                D("Evening looks used heavy silk faille with hand-finished hems.", "Design Language", [b]),
                D("Shoulders were narrow and waists cinched with wide belts.", "Design Language", [c]),
                D("The house presented the season as a return to its tailoring archive.", "Creative Direction", [h], kind="opinion"),
                D("The designer cited 1950s Paris ateliers as the starting point.", "Creative Direction", [a, h]),
                D("Critics found the tailoring precise and the evening pieces less resolved.", "Critical Analysis", [a], kind="opinion"),
                D("One review called the show the strongest of the designer's tenure.", "Critical Analysis", [b], kind="opinion")]
    fw_llm = LLM(X("collection", T(brand="Maison Test", season_text="FW2010")), fw_claims,
                 lambda p: [InterpretationDraft(section="Critical Analysis", group=None, text="Read together, the reviews describe a collection anchored in the house's tailoring codes, with the evening wear as the open question rather than the point.", claim_ids=[cid(p, "Critics found"), cid(p, "One review")])])
    run("collection", "Maison Test FW2010", fw_llm, lambda q: FW)

    # 2. period (split by tenure)
    PER = [page(f"https://press-{n}.invalid/history", "Maison Test history", "Maison Test in 2012, 2014 and 2022 under Founder Designer and Successor Designer.") for n in ("one", "two", "three")]
    def per_claims(p):
        a, b, c = (sid(p, x) for x in ("Press One", "Press Two", "Press Three"))
        return [D("The house opened its first menswear show in 2010.", "Period overview", [a, b]),
                D("Revenue doubled between 2010 and 2014.", "Industry context", [c]),
                D("The founder's collections centred on long, narrow coats.", "Design language of the period", [a, b], designers=["Founder Designer"]),
                D("The successor reopened the couture line in 2021 with sculptural gowns.", "Design language of the period", [b], designers=["Successor Designer"]),
                D("Fall 2012 introduced the house's oversized cape.", "Key collections", [a], designers=["Founder Designer"]),
                D("Couture Spring 2021 marked the line's return.", "Key collections", [c], designers=["Successor Designer"])]
    per_llm = LLM(X("brand_period", T(brand="Maison Test", period_text="2010-2022")), per_claims,
                  lambda p: [InterpretationDraft(section="Design language of the period", group="Founder Designer (2010–2015)", text="A line built on restraint: length, narrowness and grey.", claim_ids=[cid(p, "The founder's")]),
                             InterpretationDraft(section="Design language of the period", group="Successor Designer (2021–2022)", text="Volume replaced restraint once couture returned.", claim_ids=[cid(p, "The successor reopened")])])
    run("period", "Maison Test 2010-2022", per_llm, lambda q: PER)

    # 3. person
    PP = [page(f"https://press-{n}.invalid/founder", "Founder Designer profile", "Founder Designer, designer at Maison Test and before that at Other House.") for n in ("one", "two")]
    def pp_claims(p):
        a, b = sid(p, "Press One"), sid(p, "Press Two")
        return [D("Founder Designer trained in tailoring in Fixtureville before founding the house.", "Career in brief", [a, b]),
                D("Founder Designer joined Other House as head designer in 1994.", "Career in brief", [a], event=CareerEventDraft(person="Founder Designer", house="Other House", event="appointed", date="1994")),
                D("Founder Designer left Other House in 1999.", "Career in brief", [b], event=CareerEventDraft(person="Founder Designer", house="Other House", event="left", date="1999")),
                D("Founder Designer is known for narrow tailoring and grey palettes.", "Overview", [a, b]),
                D("Critics describe the designer's work as quietly architectural.", "Design signature", [a], kind="opinion")]
    pp_llm = LLM(X("person_profile", T(director="Founder Designer")), pp_claims,
                 lambda p: [InterpretationDraft(section="Design signature", group=None, text="Restraint is the signature: cut does the work that ornament does elsewhere.", claim_ids=[cid(p, "Critics describe")])])
    run("person", "Who is Founder Designer?", pp_llm, lambda q: PP, images=2)

    # 4. comparison
    def cmp_pages(q):
        who = "Founder Designer" if "Founder" in q else "Successor Designer"
        return [page(f"https://press-{n}.invalid/{who.split()[0].lower()}", f"{who} at Maison Test", f"{who} at Maison Test.") for n in ("one", "two")]
    def cmp_claims(p):
        a, b = sid(p, "Press One"), sid(p, "Press Two")
        if "Founder Designer" in p.split("\n", 1)[0]:
            return [D("The founder favoured long, narrow coats.", "Overview", [a, b]), D("The founder worked mostly in grey wool.", "Overview", [a])]
        return [D("The successor cut wide, sculptural shoulders.", "Overview", [b])]
    def cmp(p):
        f1, f2, s1 = ccid(p, "The founder favoured"), ccid(p, "The founder worked"), ccid(p, "The successor cut")
        A, B = "Maison Test · Founder Designer", "Maison Test · Successor Designer"
        return [AxisDraft(axis="Silhouette", sides=[SideDraft(side=A, keywords="long narrow coats", summary="Long, narrow coats defined the line.", claim_ids=[f1]), SideDraft(side=B, keywords="wide sculptural shoulders", summary="Shoulders widened sharply.", claim_ids=[s1])], comparison="Narrow against wide: the two tenures pull the silhouette in opposite directions.", claim_ids=[f1, s1]),
                AxisDraft(axis="Fabrics and textures", sides=[SideDraft(side=A, keywords="grey wool", summary="Grey wool was the main cloth.", claim_ids=[f2])], comparison=None, claim_ids=[])]
    cmp_llm = LLM(X("comparison", T(brand="Maison Test", director="Founder Designer"), T(brand="Maison Test", director="Successor Designer")), cmp_claims, comparison=cmp)
    run("comparison", "Founder vs Successor at Maison Test", cmp_llm, cmp_pages, images=1)

    # 5. general topic (no image search configured)
    GT = [page(f"https://press-{n}.invalid/trends", "Spring 2027 trends", "Spring 2027 trends across houses in 2027.") for n in ("one", "two", "three")]
    def gt_claims(p):
        a, b, c = (sid(p, x) for x in ("Press One", "Press Two", "Press Three"))
        return [D("Several houses showed sheer layering for Spring 2027.", "Summary", [a, b]),
                D("Quiet tailoring returned across Paris shows.", "Key themes", [a, b]),
                D("Archive reissues featured at three houses.", "Key themes", [c]),
                D("Sheer layering appeared in at least five collections.", "Key themes", [a]),
                D("Bright saturated colour was used sparingly.", "Key themes", [b]),
                D("Maison Test reissued its 2010 cape.", "Examples", [c])]
    run("topic", "Luxury fashion trends this season", LLM(X("general_topic", topic="Luxury fashion trends", rel="this season"), gt_claims), lambda q: GT, images=0)


if __name__ == "__main__":
    main()
