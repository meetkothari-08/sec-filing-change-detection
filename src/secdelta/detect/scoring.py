"""Section-level change scores used to rank filings ("Lazy Prices" style).

- `similarity`: cosine similarity of the word-count vectors of the whole prior and
  current section, the simple measure used by Cohen, Malloy & Nguyen (2020). 1.0 means
  the same words in the same proportions.
- `pct_changed`: estimated share of the current section's text that is new or rewritten.
  An added unit counts in full; a modified unit counts by how much of it was edited
  (1 - word-level text ratio), so one new sentence in a long risk factor is a small change.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass

from secdelta.detect.alignment import UnitChange

_WORD = re.compile(r"[a-z]+")


@dataclass(frozen=True)
class SectionScore:
    similarity: float
    pct_changed: float
    n_unchanged: int
    n_modified: int
    n_added: int
    n_removed: int


def cosine_tf(a: str, b: str) -> float:
    ca, cb = Counter(_WORD.findall(a.lower())), Counter(_WORD.findall(b.lower()))
    if not ca or not cb:
        return 0.0
    dot = sum(ca[w] * cb[w] for w in ca.keys() & cb.keys())
    return dot / (
        math.sqrt(sum(v * v for v in ca.values())) * math.sqrt(sum(v * v for v in cb.values()))
    )


def _changed_share(change: UnitChange) -> float:
    if change.change_type == "added":
        return 1.0
    if change.change_type == "modified":
        return 1.0 - (change.fuzzy_ratio or 0.0)
    return 0.0


def score_section(
    prior_units: list[str], current_units: list[str], changes: list[UnitChange]
) -> SectionScore:
    counts = Counter(c.change_type for c in changes)
    total_chars = sum(len(t) for t in current_units)
    changed_chars = sum(
        len(current_units[c.current_index]) * _changed_share(c)
        for c in changes
        if c.current_index is not None
    )
    return SectionScore(
        similarity=cosine_tf("\n".join(prior_units), "\n".join(current_units)),
        pct_changed=changed_chars / total_chars if total_chars else 0.0,
        n_unchanged=counts["unchanged"],
        n_modified=counts["modified"],
        n_added=counts["added"],
        n_removed=counts["removed"],
    )
