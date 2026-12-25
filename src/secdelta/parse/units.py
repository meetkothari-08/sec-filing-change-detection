"""Split a Risk Factors section into units: one risk heading plus its paragraphs.

Most 10-Ks mark each risk with an emphasized heading, in one of two styles:
  - a whole paragraph in bold/italic, followed by plain body paragraphs, or
  - a bold lead-in sentence at the start of a paragraph ("<b>We face X.</b> Body...").

Some also group risks under category headings ("Risks Related to Our Business"). A
heading that is immediately followed by another heading is treated as such a group
label, not as a risk.

If fewer than `min_headings` headings are found, the filer probably doesn't format
headings in a detectable way, so we fall back to one unit per paragraph. The split
method is recorded on every unit so the fallback rate can be measured.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from secdelta.parse.html import Block

SplitMethod = Literal["heading", "paragraph"]
MIN_HEADING_CHARS = 15  # skip tiny emphasized fragments like "Overview"
MIN_GROUP_CHARS = 8  # group labels are short ("General Risks"), but sit right above a heading
MAX_GROUP_CHARS = 80
_WORD = re.compile(r"\w+")


@dataclass(frozen=True)
class RiskUnit:
    index: int
    heading: str
    group: str
    body: str
    method: SplitMethod

    @property
    def text(self) -> str:
        return f"{self.heading}\n{self.body}".strip()

    @property
    def text_hash(self) -> str:
        return hashlib.sha256(normalize_for_hash(self.text).encode()).hexdigest()


def normalize_for_hash(text: str) -> str:
    """Lowercase words only, so whitespace or punctuation tweaks don't count as changes."""
    return " ".join(_WORD.findall(text.lower()))


def split_units(
    blocks: list[Block],
    max_heading_chars: int = 400,
    min_headings: int = 3,
    min_paragraph_chars: int = 40,
) -> list[RiskUnit]:
    def is_heading(b: Block) -> bool:
        return b.emphasized and MIN_HEADING_CHARS <= len(b.text) <= max_heading_chars

    n_headings = sum(1 for b in blocks if is_heading(b) or b.lead)
    if n_headings < min_headings:
        return _paragraph_units(blocks, min_paragraph_chars)
    return _heading_units(blocks, is_heading)


def _heading_units(blocks: list[Block], is_heading) -> list[RiskUnit]:
    units: list[RiskUnit] = []
    group = ""
    heading = ""
    body: list[str] = []

    def flush() -> None:
        if heading or body:
            units.append(RiskUnit(len(units), heading, group, "\n".join(body), "heading"))

    for i, block in enumerate(blocks):
        if i + 1 < len(blocks) and _is_group_label(block, blocks[i + 1], is_heading):
            flush()  # an emphasized line directly above a heading is a group label
            heading, body = "", []
            group = block.text
            continue
        if is_heading(block):
            flush()
            heading, body = block.text, []
        elif block.lead:
            flush()
            heading = block.lead
            body = (
                [block.text[len(block.lead) :].strip()]
                if block.text.startswith(block.lead)
                else [block.text]
            )
            body = [b for b in body if b]
        else:
            body.append(block.text)
    flush()
    return units


def _is_group_label(block: Block, following: Block, is_heading) -> bool:
    if not block.emphasized or len(block.text) < MIN_GROUP_CHARS:
        return False
    if is_heading(following):
        return True
    # "OPERATIONAL RISKS" above a paragraph that starts with its own bold sentence
    return bool(following.lead) and len(block.text) <= MAX_GROUP_CHARS and block.text[-1] != "."


def _paragraph_units(blocks: list[Block], min_chars: int) -> list[RiskUnit]:
    paragraphs = [b.text for b in blocks if len(b.text) >= min_chars]
    return [RiskUnit(i, "", "", text, "paragraph") for i, text in enumerate(paragraphs)]
