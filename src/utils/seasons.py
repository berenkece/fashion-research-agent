import re
import unicodedata

from pydantic import BaseModel, Field

from src.models.query import Line, SeasonType

# Approximate show month of each season, as (year offset, month) relative to
# the season's own year. Fashion seasons are shown ahead of their name:
# Resort 2026 ~ May 2025, SS 2026 ~ Sep 2025, Pre-Fall 2026 ~ Dec 2025,
# Couture SS 2026 ~ Jan 2026, FW 2026 ~ Mar 2026, Couture FW 2026 ~ Jul 2026.
# Only the ordering matters: it lets tenure boundaries work across lines.
_SHOW_MONTH: dict[SeasonType, tuple[int, int]] = {
    SeasonType.RESORT: (-1, 5),
    SeasonType.SS: (-1, 9),
    SeasonType.PRE_FALL: (-1, 12),
    SeasonType.COUTURE_SS: (0, 1),
    SeasonType.FW: (0, 3),
    SeasonType.COUTURE_FW: (0, 7),
}

LINE_SEASON_TYPES: dict[Line, tuple[SeasonType, ...]] = {
    Line.WOMENSWEAR_RTW: (SeasonType.SS, SeasonType.FW),
    Line.MENSWEAR: (SeasonType.SS, SeasonType.FW),
    Line.COUTURE: (SeasonType.COUTURE_SS, SeasonType.COUTURE_FW),
    Line.PRE_COLLECTION: (SeasonType.PRE_FALL, SeasonType.RESORT),
}

_TO_COUTURE = {SeasonType.SS: SeasonType.COUTURE_SS, SeasonType.FW: SeasonType.COUTURE_FW}
_FROM_COUTURE = {couture: ready for ready, couture in _TO_COUTURE.items()}


def season_key(season_type: SeasonType, year: int) -> int:
    """Month index (year * 12 + month) of a season's approximate show."""
    offset, month = _SHOW_MONTH[SeasonType(season_type)]
    return (year + offset) * 12 + month


def default_line(season_type: SeasonType | None) -> Line:
    if season_type in LINE_SEASON_TYPES[Line.COUTURE]:
        return Line.COUTURE
    if season_type in LINE_SEASON_TYPES[Line.PRE_COLLECTION]:
        return Line.PRE_COLLECTION
    return Line.WOMENSWEAR_RTW


def season_for_line(season_type: SeasonType, line: Line) -> SeasonType | None:
    """The equivalent season on another line (FW -> COUTURE_FW), or None."""
    season_type = SeasonType(season_type)
    allowed = LINE_SEASON_TYPES[line]
    if season_type in allowed:
        return season_type
    mapped = _TO_COUTURE.get(season_type) or _FROM_COUTURE.get(season_type)
    return mapped if mapped in allowed else None


class SeasonResolution(BaseModel):
    candidates: list[SeasonType] = Field(default_factory=list)
    season_year: int | None = None
    ambiguous: bool = False
    # True when the year came from a two-digit code ("FW07") and the century
    # was inferred from the reference year. Callers should surface this.
    year_inferred: bool = False


# Two-digit years resolve to the latest matching year up to this many years
# after the reference year, so announced upcoming seasons ("Resort 28") still
# land in the right century. No brand-specific history is assumed.
_FUTURE_WINDOW = 2

_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_COMPACT_YEAR = re.compile(r"\b(?:fw|aw|ss)\s*'?(\d{2})\b")

_PRE_FALL = re.compile(r"\bpre[-\s]?fall\b")
_RESORT = re.compile(r"\b(?:cruise|resort)\b")
_FW = re.compile(
    r"\b(?:fall|autumn)\s*[-/]?\s*winter\b"  # Fall/Winter, Autumn-Winter, Fall Winter
    r"|\b[fa]\s*/\s*w\b"  # F/W, A/W
    r"|\b(?:fw|aw)(?:'?\d{2}(?:\d{2})?)?\b"  # FW, AW2025, FW07
    r"|\b(?:autumn|winter)\b"
)
_SS = re.compile(
    r"\bspring\s*[-/]?\s*summer\b"
    r"|\bs\s*/\s*s\b"
    r"|\bss(?:'?\d{2}(?:\d{2})?)?\b"
    r"|\b(?:spring|summer)\b"
)
_FALL = re.compile(r"\bfall\b")
_COUTURE = re.compile(r"\bcouture\b")


def _season_year(text: str, reference_year: int | None) -> tuple[int | None, bool]:
    match = _YEAR.search(text)
    if match:
        return int(match.group(0)), False
    compact = _COMPACT_YEAR.search(text)
    if compact and reference_year is not None:
        latest = reference_year + _FUTURE_WINDOW
        year = latest - (latest - int(compact.group(1))) % 100
        return year, True
    return None, False


def normalize_season(value: str, reference_year: int | None = None) -> SeasonResolution:
    """Map free-text season names to SeasonType candidates.

    Never guesses: a bare "Fall" (Pre-Fall vs FW) or a bare "Couture"
    (spring vs fall couture) returns every candidate with ambiguous=True.
    A two-digit year ("SS26") needs `reference_year` (the query's as_of_date
    year); without it the year stays None, with it `year_inferred` is True.
    """
    text = re.sub(r"\s+", " ", value.strip()).casefold()
    year, year_inferred = _season_year(text, reference_year)
    couture = bool(_COUTURE.search(text))

    def resolved(*candidates: SeasonType) -> SeasonResolution:
        return SeasonResolution(
            candidates=list(candidates),
            season_year=year,
            ambiguous=len(candidates) > 1,
            year_inferred=year_inferred,
        )

    # Order matters: "Pre-Fall" must win over "Fall", explicit FW/SS over bare "Fall".
    if _PRE_FALL.search(text):
        return resolved(SeasonType.PRE_FALL)
    if _RESORT.search(text):
        return resolved(SeasonType.RESORT)
    if _FW.search(text):
        return resolved(SeasonType.COUTURE_FW if couture else SeasonType.FW)
    if _SS.search(text):
        return resolved(SeasonType.COUTURE_SS if couture else SeasonType.SS)
    if _FALL.search(text):
        # Couture has no pre-fall, so "Fall Couture" is unambiguous.
        if couture:
            return resolved(SeasonType.COUTURE_FW)
        return resolved(SeasonType.PRE_FALL, SeasonType.FW)
    if couture:
        return resolved(SeasonType.COUTURE_SS, SeasonType.COUTURE_FW)
    return SeasonResolution(season_year=year, year_inferred=year_inferred)


# ---------------------------------------------------------------- relative time

_MAIN_SEASONS = (SeasonType.SS, SeasonType.FW)


def relative_season(as_of_year: int, as_of_month: int, offset: int = 0) -> tuple[SeasonType, int]:
    """Main runway season relative to a date: offset 0 = the latest season shown
    on or before that month ("this season"), -1 = the one before, +1 = the next.
    """
    now = as_of_year * 12 + as_of_month
    seasons = sorted(
        ((kind, year) for year in range(as_of_year - 2, as_of_year + 4) for kind in _MAIN_SEASONS),
        key=lambda season: season_key(*season),
    )
    current = max(i for i, season in enumerate(seasons) if season_key(*season) <= now)
    return seasons[current + offset]


_RELATIVE_PHRASES = {
    -1: re.compile(r"\b(?:last|previous|past) season\b"),
    1: re.compile(r"\b(?:next|upcoming|coming) season\b"),
    0: re.compile(r"\b(?:this|current|latest) season\b|\bright now\b|\bcurrently\b"),
}


def relative_season_offset(text: str) -> int | None:
    lowered = text.casefold()
    for offset, pattern in _RELATIVE_PHRASES.items():
        if pattern.search(lowered):
            return offset
    return None


# --------------------------------------------------------------------- periods


class PeriodResolution(BaseModel):
    year_from: int | None = None
    year_to: int | None = None
    year_inferred: bool = False


_DECADE = re.compile(r"(?<!\d)((?:19|20)\d0)'?s\b")
_SHORT_DECADE = re.compile(r"(?<![\d])'?(\d0)'?s\b")
_RANGE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*(?:-|–|—|to|until|through)\s*((?:19|20)\d{2})(?!\d)")
_SINCE = re.compile(r"\b(?:since|from|after)\s+((?:19|20)\d{2})(?!\d)")
_UNTIL = re.compile(r"\b(?:until|before|up to)\s+((?:19|20)\d{2})(?!\d)")
_SINGLE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


def parse_period(text: str, reference_year: int | None = None) -> PeriodResolution:
    """Turn a period phrase into a year range: "the 1990s" -> 1990-1999,
    "2013-2025", "since 2016" -> 2016-open, "in 2016" -> 2016-2016.
    A two-digit decade ("the 90s") needs reference_year: it resolves to the
    latest such decade not after it, with year_inferred=True.
    """
    lowered = text.casefold()
    if match := _DECADE.search(lowered):
        start = int(match.group(1))
        return PeriodResolution(year_from=start, year_to=start + 9)
    if match := _RANGE.search(lowered):
        return PeriodResolution(year_from=int(match.group(1)), year_to=int(match.group(2)))
    if match := _SINCE.search(lowered):
        return PeriodResolution(year_from=int(match.group(1)))
    if match := _UNTIL.search(lowered):
        return PeriodResolution(year_to=int(match.group(1)))
    if match := _SINGLE.search(lowered):
        year = int(match.group(1))
        return PeriodResolution(year_from=year, year_to=year)
    if (match := _SHORT_DECADE.search(lowered)) and reference_year is not None:
        decade = int(match.group(1))
        start = reference_year - (reference_year - decade) % 100
        return PeriodResolution(year_from=start, year_to=start + 9, year_inferred=True)
    return PeriodResolution()


# ------------------------------------------------------- seasons in source pages


class SeasonMention(BaseModel):
    """A season + year named in a page's URL slug or title ("fall-2007-couture")."""

    candidates: list[SeasonType]
    year: int
    line: Line | None = None  # only when the page says it (menswear, couture, ready-to-wear, pre-collections)
    text: str  # the words it was read from, for reasons/notes


_TOKEN = re.compile(r"[a-z0-9]+")
_YEAR_TOKEN = re.compile(r"(?:19|20)\d{2}")
_COMPACT_TOKEN = re.compile(r"(fw|aw|ss)((?:19|20)\d{2}|\d{2})")
# Words that can belong to a season phrase around a year.
_SEASON_WORDS = {"pre", "prefall", "fall", "autumn", "winter", "spring", "summer", "resort", "cruise", "fw", "aw", "ss"}
_SEASON_PAIRS = {("f", "w"), ("a", "w"), ("s", "s")}  # F/W, A/W, S/S split by tokenizing
_QUALIFIERS = {"couture", "haute", "ready", "to", "wear", "rtw", "menswear", "mens", "men", "homme", "womenswear"}
_MENSWEAR_WORDS = {"menswear", "mens", "men", "homme"}
_MAX_LOOKBACK = 5


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def find_season_mentions(text: str, reference_year: int | None = None) -> list[SeasonMention]:
    """Every season + year a page names, e.g. in a URL slug or title.

    Only a season word next to a year counts ("fall-2007", "Haute Couture
    Autumn/Winter 2016", "FW07"), so ordinary words ("the rise and fall") are
    ignored. Publishers name pre-collections explicitly ("Pre-Fall"), so a bare
    "Fall" next to a year is read as FW here, unlike a user's query.
    """
    tokens = _TOKEN.findall(_fold(text))
    mentions: list[SeasonMention] = []
    for index, token in enumerate(tokens):
        if compact := _COMPACT_TOKEN.fullmatch(token):
            phrase = [compact.group(1), *_qualifiers_after(tokens, index + 1)]
            year_text = compact.group(2)
            if len(year_text) == 4:
                year = int(year_text)
            elif reference_year is not None:
                year, _ = _season_year(f"{compact.group(1)}{year_text}", reference_year)
            else:
                continue
        elif _YEAR_TOKEN.fullmatch(token):
            before = _season_words_before(tokens, index)
            if any(word in _SEASON_WORDS for word in before):
                after = _qualifiers_after(tokens, index + 1)
            else:
                # No season before the year: it may follow ("2007 Fall Couture").
                after = _words_after(tokens, index + 1, _SEASON_WORDS | _QUALIFIERS)
            phrase = [*before, *after]
            year = int(token)
        else:
            continue
        mention = _mention(phrase, year)
        if mention is not None:
            mentions.append(mention)
    return mentions


def _season_words_before(tokens: list[str], index: int) -> list[str]:
    words: list[str] = []
    position = index - 1
    while position >= 0 and len(words) < _MAX_LOOKBACK:
        word = tokens[position]
        pair = (tokens[position - 1], word) if position >= 1 else None
        if pair in _SEASON_PAIRS:
            words[:0] = ["fw" if pair[1] == "w" else "ss"]
            position -= 2
        elif word in _SEASON_WORDS or word in _QUALIFIERS:
            words.insert(0, word)
            position -= 1
        else:
            break
    return words


def _qualifiers_after(tokens: list[str], start: int) -> list[str]:
    # Skip the end of a year range: "Fall-Winter 2007-2008 Couture", "Fall/Winter 2016/17".
    if start < len(tokens) and re.fullmatch(r"(?:19|20)?\d{2}", tokens[start]):
        start += 1
    return _words_after(tokens, start, _QUALIFIERS)


def _words_after(tokens: list[str], start: int, allowed: set[str]) -> list[str]:
    words: list[str] = []
    for word in tokens[start : start + 4]:
        if word not in allowed:
            break
        words.append(word)
    return words


def _mention(phrase: list[str], year: int) -> SeasonMention | None:
    if not any(word in _SEASON_WORDS or word == "couture" for word in phrase):
        return None
    text = " ".join(phrase)
    found = normalize_season(text).candidates
    if not found:
        return None
    if set(found) == {SeasonType.PRE_FALL, SeasonType.FW}:
        found = [SeasonType.FW]  # no "pre" in the phrase: a bare "Fall" on a page is FW
    words = set(phrase)
    line: Line | None = None
    if words & _MENSWEAR_WORDS:
        line = Line.MENSWEAR
    elif all(season in LINE_SEASON_TYPES[Line.COUTURE] for season in found):
        line = Line.COUTURE
    elif all(season in LINE_SEASON_TYPES[Line.PRE_COLLECTION] for season in found):
        line = Line.PRE_COLLECTION
    elif {"ready", "wear"} <= words or words & {"rtw", "womenswear"}:
        line = Line.WOMENSWEAR_RTW
    return SeasonMention(candidates=found, year=year, line=line, text=f"{text} {year}")


# ----------------------------------------------------------- periods in pages

_SHORT_DECADE_MENTION = re.compile(r"(?<![\w'])'?(\d)0'?s\b")
_DECADE_MENTION = re.compile(r"(?<!\d)((?:19|20)\d)0'?s\b")
_ANY_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


def mentions_period(text: str, year_from: int | None, year_to: int | None) -> bool:
    """True if the text names a year in [year_from, year_to] or a decade that
    lies inside the range or contains it ("1990s", "'90s", "90s").
    Open ends are unbounded."""
    low = year_from or 1
    high = year_to or 9999
    folded = _fold(text).replace("’", "'")
    if any(low <= int(match) <= high for match in _ANY_YEAR.findall(folded)):
        return True
    decades = [int(match) * 10 for match in _DECADE_MENTION.findall(folded)]
    for digit in _SHORT_DECADE_MENTION.findall(folded):
        # Two-digit decade ("'90s"): either century may fit the range.
        decades += [century + int(digit) * 10 for century in (1900, 2000)]
    return any((low <= start and start + 9 <= high) or (start <= low and high <= start + 9) for start in decades)
