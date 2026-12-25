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
from dataclasses import dataclass

from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning

BLOCK_TAGS = ["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"]
REMOVE_TAGS = ["script", "style", "head", "title", "ix:header"]
EMPHASIS_TAGS = {"b", "strong", "i", "em", "u"}

_BOLD_STYLE = re.compile(r"font-weight\s*:\s*(bold|[6-9]00)", re.I)
_ITALIC_STYLE = re.compile(r"font-style\s*:\s*italic", re.I)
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


@dataclass(frozen=True)
class Block:
    text: str
    emphasized: bool = False
    lead: str = ""  # leading emphasized run inside a non-emphasized paragraph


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
    return _drop_repeated_lines(blocks)


def _element_to_block(el: Tag) -> Block | None:
    separator = " " if el.name == "tr" else ""
    text = normalize_ws(el.get_text(separator))
    if not text or _PAGE_ARTIFACT.match(text):
        return None

    runs = [(normalize_ws(str(s)), _is_emphasized(s, el)) for s in el.find_all(string=True)]
    runs = [(t, emph) for t, emph in runs if t]
    if not runs:
        return None
    if all(emph for _, emph in runs):
        return Block(text=text, emphasized=True)
    return Block(text=text, emphasized=False, lead=_leading_emphasis(runs))


def _leading_emphasis(runs: list[tuple[str, bool]]) -> str:
    lead_parts = []
    for text, emph in runs:
        if not emph:
            break
        lead_parts.append(text)
    lead = normalize_ws(" ".join(lead_parts))
    return lead if len(lead) >= LEAD_MIN_CHARS else ""


def _is_emphasized(node: NavigableString, stop: Tag) -> bool:
    """True if any ancestor up to (and including) `stop` makes this text bold/italic/underlined."""
    parent = node.parent
    while parent is not None:
        if parent.name in EMPHASIS_TAGS:
            return True
        style = parent.get("style") or ""
        if style and (
            _BOLD_STYLE.search(style)
            or _ITALIC_STYLE.search(style)
            or _UNDERLINE_STYLE.search(style)
        ):
            return True
        if parent is stop:
            return False
        parent = parent.parent
    return False


def _footer_key(text: str) -> str:
    """Running headers/footers usually differ only by page number: compare without digits."""
    return re.sub(r"\d+", "#", text)


def _drop_repeated_lines(blocks: list[Block]) -> list[Block]:
    counts = Counter(_footer_key(b.text) for b in blocks if len(b.text) <= REPEATED_LINE_MAX_CHARS)
    repeated = {k for k, n in counts.items() if n >= REPEATED_LINE_MIN_COUNT}
    return [
        b
        for b in blocks
        if len(b.text) > REPEATED_LINE_MAX_CHARS or _footer_key(b.text) not in repeated
    ]
