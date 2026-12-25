"""Turn a filing's HTML into a flat list of text blocks.

EDGAR HTML is messy: inline-XBRL wrappers, layout tables, page headers and footers,
and formatting expressed through inline CSS rather than <b>/<h2> tags. Everything
downstream (section extraction, risk-unit splitting) works on the same simple
structure produced here:

    Block(text="Risks Related to Our Business", emphasized=True, lead="...")

A block is the text of one *leaf* block element: a <p>, <div>, <li>, <tr> or heading
that has no other block elements inside it. `emphasized` means all of its text is bold,
italic or underlined, which is how most filers mark risk-factor headings. `lead` is a
bold/italic run at the start of an otherwise normal paragraph ("<b>We face risks.</b>
Body..."), the other common heading style.
"""

import re
import warnings
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning

BLOCK_TAGS = ["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"]
REMOVE_TAGS = ["script", "style", "head", "title", "ix:header"]
BOLD_TAGS = {"b", "strong", "h1", "h2", "h3", "h4", "h5", "h6"}
ITALIC_TAGS = {"i", "em"}

_WEIGHT_STYLE = re.compile(r"font-weight\s*:\s*(\w+)", re.I)
_ITALIC_STYLE = re.compile(r"font-style\s*:\s*(\w+)", re.I)
_SIZE_STYLE = re.compile(r"font-size\s*:\s*([\d.]+)pt", re.I)
_UNDERLINE_STYLE = re.compile(r"text-decoration[^;]*underline", re.I)
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none", re.I)
_PAGE_ARTIFACT = re.compile(
    r"^(\d{1,3}|[ivxlc]{1,6}|page \d+|parts [iv]+ and [iv]+"
    r"|table of contents|index to financial statements)$",
    re.I,
)
_WS = re.compile(r"\s+")

# A line repeated this many times is a running header/footer, not content.
REPEATED_LINE_MIN_COUNT = 5
REPEATED_LINE_MAX_CHARS = 120
LEAD_MIN_CHARS = 25
# Some filers (Intel) mark headings only by size: at least this much larger than body text.
LARGE_TEXT_RATIO = 1.2
LARGE_TEXT_MAX_CHARS = 400
# A page header like "Risk Factors" may be the section's only title, so when it starts a
# new run of pages (not seen for this many blocks) its first occurrence is kept.
SECTION_TITLES = {"risk factors"}
TITLE_RUN_GAP_BLOCKS = 100


@dataclass(frozen=True)
class Block:
    text: str
    emphasized: bool = False
    lead: str = ""  # leading emphasized run inside a non-emphasized paragraph
    size: float | None = field(default=None, compare=False)  # smallest font size, in points


def normalize_ws(text: str) -> str:
    return _WS.sub(" ", text.replace("\xa0", " ")).strip()


def html_to_blocks(html: str | bytes) -> list[Block]:
    with warnings.catch_warnings():
        # Inline-XBRL filings start with an XML declaration but are HTML documents.
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(REMOVE_TAGS):
        tag.decompose()
    for tag in soup.find_all(style=_HIDDEN_STYLE):
        tag.decompose()

    blocks = []
    for el in soup.find_all(BLOCK_TAGS):
        if el.find(BLOCK_TAGS) is not None:
            continue  # not a leaf; its children are visited on their own
        block = _element_to_block(el)
        if block is not None:
            blocks.append(block)
    return _drop_repeated_lines(_mark_large_text(blocks))


def _mark_large_text(blocks: list[Block]) -> list[Block]:
    """Treat short text clearly larger than the document's body text as emphasized."""
    chars_by_size: Counter[float] = Counter()
    for b in blocks:
        if b.size:
            chars_by_size[b.size] += len(b.text)
    if not chars_by_size:
        return blocks
    body_size = chars_by_size.most_common(1)[0][0]
    return [
        replace(b, emphasized=True, lead="")
        if b.size and b.size >= body_size * LARGE_TEXT_RATIO and len(b.text) <= LARGE_TEXT_MAX_CHARS
        else b
        for b in blocks
    ]


def _element_to_block(el: Tag) -> Block | None:
    separator = " " if el.name == "tr" else ""
    text = normalize_ws(el.get_text(separator))
    if not text or _PAGE_ARTIFACT.match(text):
        return None

    strings = [s for s in el.find_all(string=True) if normalize_ws(str(s))]
    runs = [(normalize_ws(str(s)), _is_emphasized(s, el)) for s in strings]
    sizes = [size for s in strings if (size := _font_size(s, el))]
    size = min(sizes) if sizes else None
    if not runs:
        return None
    if all(emph for _, emph in runs):
        return Block(text=text, emphasized=True, size=size)
    return Block(text=text, emphasized=False, lead=_leading_emphasis(runs), size=size)


def _leading_emphasis(runs: list[tuple[str, bool]]) -> str:
    lead_parts = []
    for text, emph in runs:
        if not emph:
            break
        lead_parts.append(text)
    lead = normalize_ws(" ".join(lead_parts))
    return lead if len(lead) >= LEAD_MIN_CHARS else ""


def _ancestors(node: NavigableString, stop: Tag) -> Iterator[Tag]:
    parent = node.parent
    while parent is not None:
        yield parent
        if parent is stop:
            return
        parent = parent.parent


def _is_emphasized(node: NavigableString, stop: Tag) -> bool:
    """Bold, italic or underlined, following CSS inheritance: the closest element that sets
    a property wins, so `font-weight:normal` inside a bold paragraph is not bold."""
    bold: bool | None = None
    italic: bool | None = None
    for el in _ancestors(node, stop):
        style = el.get("style") or ""
        if el.name == "u" or _UNDERLINE_STYLE.search(style):
            return True  # underline is drawn through descendants, so any ancestor counts
        if bold is None:
            if m := _WEIGHT_STYLE.search(style):
                bold = _is_bold_weight(m.group(1))
            elif el.name in BOLD_TAGS:
                bold = True
        if italic is None:
            if m := _ITALIC_STYLE.search(style):
                italic = m.group(1).lower() in ("italic", "oblique")
            elif el.name in ITALIC_TAGS:
                italic = True
    return bool(bold or italic)


def _is_bold_weight(value: str) -> bool:
    return int(value) >= 600 if value.isdigit() else value.lower() in ("bold", "bolder")


def _font_size(node: NavigableString, stop: Tag) -> float | None:
    for el in _ancestors(node, stop):
        if m := _SIZE_STYLE.search(el.get("style") or ""):
            return float(m.group(1))
    return None


def _footer_key(text: str) -> str:
    """Running headers/footers usually differ only by page number: compare without digits."""
    return re.sub(r"\d+", "#", text)


def _drop_repeated_lines(blocks: list[Block]) -> list[Block]:
    counts = Counter(_footer_key(b.text) for b in blocks if len(b.text) <= REPEATED_LINE_MAX_CHARS)
    repeated = {k for k, n in counts.items() if n >= REPEATED_LINE_MIN_COUNT}
    kept = []
    last_seen: dict[str, int] = {}
    for i, b in enumerate(blocks):
        if len(b.text) <= REPEATED_LINE_MAX_CHARS and _footer_key(b.text) in repeated:
            title = b.text.lower()
            starts_run = i - last_seen.get(title, -TITLE_RUN_GAP_BLOCKS) >= TITLE_RUN_GAP_BLOCKS
            last_seen[title] = i
            if title not in SECTION_TITLES or not starts_run:
                continue
        kept.append(b)
    return kept
