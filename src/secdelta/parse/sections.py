"""Find a 10-K item (e.g. Item 1A Risk Factors) in a list of text blocks.

Strategy, in order (see docs/decisions/0003):

1. **Item headings.** Every short block that starts with "Item 1A" is a candidate start.
   The section runs until the next heading of a following item ("Item 1B", "Item 2"...).
   The table of contents also contains "Item 1A ... Item 1B", but with almost nothing in
   between, so we keep the candidate with the *largest* body. That one rule skips the TOC.
2. **Title fallback.** Some filers (often large banks) put a cross-reference index in the
   10-K: "Item 1A" points to pages of an annual report included later, where the section
   appears only under its title ("Risk Factors"). If step 1 finds nothing usable, look
   for a short block that is just the title and read until the next major heading.
3. Otherwise return status "not_found" with confidence 0, and log it. Never silently
   return an empty section.

Every result carries a confidence score and the method used, so extraction quality can
be measured (Week 5) and low-confidence sections can be reviewed or excluded.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Literal

from secdelta.parse.html import Block

logger = logging.getLogger(__name__)

Status = Literal["ok", "low_confidence", "cross_reference", "not_found"]

HEADING_MAX_CHARS = 200
MAJOR_HEADING_MAX_CHARS = 100
_CROSS_REF = re.compile(
    r"incorporated (herein )?by reference|see (the )?(section|pages?|caption)|"
    r"is (included|set forth|contained) (in|under)",
    re.I,
)
_ANY_ITEM = re.compile(r"^item\s*\d{1,2}[a-c]?\b")


@dataclass(frozen=True)
class SectionSpec:
    key: str
    start: re.Pattern[str]
    title: re.Pattern[str]
    ends: tuple[re.Pattern[str], ...]


def _p(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.I)


SECTION_SPECS: dict[str, SectionSpec] = {
    "1A": SectionSpec(
        "1A",
        _p(r"^item\s*1a\b"),
        _p(r"risk\s+factors"),
        (_p(r"^item\s*1b\b"), _p(r"^item\s*1c\b"), _p(r"^item\s*2\b")),
    ),
    "3": SectionSpec(
        "3",
        _p(r"^item\s*3\b"),
        _p(r"legal\s+proceedings"),
        (_p(r"^item\s*4\b"), _p(r"^part\s+ii\b")),
    ),
    "7": SectionSpec(
        "7",
        _p(r"^item\s*7\b(?!\s*a)"),
        _p(r"management.{0,3}s\s+discussion"),
        (_p(r"^item\s*7a\b"), _p(r"^item\s*8\b")),
    ),
    "9A": SectionSpec(
        "9A",
        _p(r"^item\s*9a\b"),
        _p(r"controls\s+and\s+procedures"),
        (_p(r"^item\s*9b\b"), _p(r"^item\s*10\b"), _p(r"^part\s+iii\b")),
    ),
}

# Headings that typically follow a section in annual-report style filings (title fallback).
MAJOR_TITLES = _p(
    r"^(unresolved staff comments|properties|legal proceedings|cybersecurity|"
    r"management.{0,3}s discussion|selected financial data|market for|"
    r"quantitative and qualitative|financial statements|controls and procedures|"
    r"supervision and regulation|forward.looking statements|executive officers|"
    r"sustainability and other esg|human capital resources|managing global risk|"
    r"critical accounting|controls over financial|management.{0,3}s report|"
    r"consolidated (statement|balance)|report of independent|"
    r"recent accounting developments|supplemental information|managing committee|"
    r"information about our executive|sales and marketing$|sustainability$|"
    r"climate change and net zero|market for our common)"
)


@dataclass
class SectionResult:
    section: str
    status: Status
    method: str
    confidence: float
    blocks: list[Block] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(b.text for b in self.blocks)

    @property
    def n_chars(self) -> int:
        return sum(len(b.text) for b in self.blocks)


def extract_section(blocks: list[Block], section: str, min_chars: int = 2000) -> SectionResult:
    spec = SECTION_SPECS[section]
    keys = [_match_key(b.text) for b in blocks]

    by_heading = _extract_by_item_heading(blocks, keys, spec)
    if by_heading is not None and by_heading.n_chars >= min_chars:
        return by_heading

    by_title = _extract_by_title(blocks, keys, spec)
    if by_title is not None and by_title.n_chars >= min_chars:
        if by_heading is not None:
            by_title.warnings.append("item heading body too short; used title fallback")
        return by_title

    best = by_heading or by_title
    if best is not None:
        if _CROSS_REF.search(best.text):
            best.status, best.confidence = "cross_reference", 0.2
            best.warnings.append("section looks like a cross-reference to another document")
        else:
            best.status, best.confidence = "low_confidence", min(best.confidence, 0.3)
            best.warnings.append(f"section shorter than {min_chars} chars")
        logger.warning(
            "section_short section=%s status=%s chars=%d", section, best.status, best.n_chars
        )
        return best

    logger.warning("section_not_found section=%s blocks=%d", section, len(blocks))
    return SectionResult(section, "not_found", "none", 0.0, warnings=["no heading matched"])


def _extract_by_item_heading(
    blocks: list[Block], keys: list[str], spec: SectionSpec
) -> SectionResult | None:
    candidates = [
        i for i, k in enumerate(keys) if len(k) <= HEADING_MAX_CHARS and spec.start.match(k)
    ]
    best: SectionResult | None = None
    for start in candidates:
        end = _find_end(keys, start, spec.ends)
        title_found = bool(spec.title.search(keys[start])) or (
            start + 1 < len(keys) and bool(spec.title.match(keys[start + 1]))
        )
        body_start = start + 2 if title_found and not spec.title.search(keys[start]) else start + 1
        body = blocks[body_start : end if end is not None else len(blocks)]

        confidence = 0.95
        warnings = []
        if end is None:
            confidence, warnings = 0.6, ["end heading not found; read to end of document"]
        elif not title_found:
            confidence, warnings = 0.8, ["section title not found next to item heading"]

        result = SectionResult(spec.key, "ok", "item_heading", confidence, body, warnings)
        if best is None or result.n_chars > best.n_chars:
            best = result
    return best


def _extract_by_title(
    blocks: list[Block], keys: list[str], spec: SectionSpec
) -> SectionResult | None:
    best: SectionResult | None = None
    for i, key in enumerate(keys):
        if len(key) > MAJOR_HEADING_MAX_CHARS or not spec.title.fullmatch(key.rstrip(". ")):
            continue
        end = next(
            (
                j
                for j in range(i + 1, len(keys))
                if len(keys[j]) <= MAJOR_HEADING_MAX_CHARS
                and (_ANY_ITEM.match(keys[j]) or MAJOR_TITLES.match(keys[j]))
                and not spec.title.match(keys[j])
            ),
            None,
        )
        body = blocks[i + 1 : end if end is not None else len(blocks)]
        confidence = 0.6 if end is not None else 0.4
        result = SectionResult(spec.key, "ok", "title_fallback", confidence, body)
        if end is None:
            result.warnings.append("end heading not found; read to end of document")
        if best is None or result.n_chars > best.n_chars:
            best = result
    return best


def _find_end(keys: list[str], start: int, ends: tuple[re.Pattern[str], ...]) -> int | None:
    for j in range(start + 1, len(keys)):
        if len(keys[j]) <= HEADING_MAX_CHARS and any(p.match(keys[j]) for p in ends):
            return j
    return None


def _match_key(text: str) -> str:
    """Lowercase, drop punctuation between 'Item' and its number: 'ITEM 1A.' -> 'item 1a'."""
    key = text.lower().replace("’", "'")
    key = re.sub(r"^item\s*(\d{1,2})\s*([a-c])?\s*[.:\-–—]*\s*", r"item \1\2 ", key)
    return key.strip()
