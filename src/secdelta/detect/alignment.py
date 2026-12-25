"""Match this year's risk units to last year's and label each change.

Steps (see docs/decisions/0005):

1. **Exact pass.** Units whose normalized text is identical are matched first and are
   `unchanged` with similarity 1.0. Most risk factors don't change year to year, so this
   handles the bulk cheaply, before any embedding.
2. **Embedding pass.** Remaining units are embedded; the cosine-similarity matrix is
   built; pairs are matched greedily from most to least similar, one-to-one, as long as
   similarity >= `modified_threshold`. Greedy matching handles reordering naturally:
   position plays no role, only content.
3. **Label.** A matched pair is `unchanged` only if cosine >= `unchanged_threshold` AND
   the word-level text ratio >= `unchanged_min_fuzzy` AND no run of more than
   `unchanged_max_edit_words` words was changed (in a long risk factor, a whole new
   sentence barely moves the ratio) AND no number or negation word
   ("not", "no", "never", ...) was added or removed. Embeddings and even the text ratio
   can score "could disrupt" vs "could not disrupt" as near-identical, but the meaning
   flipped. Otherwise `modified`. Unmatched current units are `added`;
   unmatched prior units are `removed`.

Known limitation: one risk split into two (or two merged into one) shows up as one
`modified` plus one `added`/`removed`. Handling many-to-one is a listed later improvement.
"""

import difflib
import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import numpy as np

from secdelta.config import AlignmentSettings
from secdelta.detect.embeddings import Embedder
from secdelta.parse.units import normalize_for_hash

ChangeType = Literal["unchanged", "modified", "added", "removed"]

NEGATIONS = frozenset({"not", "no", "never", "nor", "none", "cannot", "without", "neither"})
_TOKEN = re.compile(r"[a-z]+(?:'t)?|\d[\d,.]*%?")


@dataclass(frozen=True)
class UnitChange:
    change_type: ChangeType
    current_index: int | None
    prior_index: int | None
    similarity: float | None
    fuzzy_ratio: float | None


def alignment_version(settings: AlignmentSettings, embedder_name: str) -> str:
    """Identifies the exact alignment config, so results can be recomputed when it changes."""
    raw = (
        f"{embedder_name}|{settings.unchanged_threshold}|{settings.modified_threshold}"
        f"|{settings.unchanged_min_fuzzy}|{sorted(settings.name_aliases.items())}"
        "|{settings.unchanged_max_edit_words}|critical-words-v1|pct-changed-v2"
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def apply_aliases(text: str, aliases: dict[str, str]) -> str:
    """Rewrite old company names to the new one, for comparison only (stored text is raw)."""
    for old, new in aliases.items():
        text = text.replace(old, new)
    return text


def align_units(
    prior: list[str], current: list[str], embedder: Embedder, settings: AlignmentSettings
) -> list[UnitChange]:
    prior = [apply_aliases(t, settings.name_aliases) for t in prior]
    current = [apply_aliases(t, settings.name_aliases) for t in current]
    changes: list[UnitChange] = []
    free_prior = set(range(len(prior)))
    free_current = set(range(len(current)))

    # 1. exact matches on normalized text
    prior_by_text: dict[str, list[int]] = {}
    for i, text in enumerate(prior):
        prior_by_text.setdefault(normalize_for_hash(text), []).append(i)
    for j, text in enumerate(current):
        candidates = prior_by_text.get(normalize_for_hash(text))
        if candidates:
            i = candidates.pop(0)
            free_prior.discard(i)
            free_current.discard(j)
            changes.append(UnitChange("unchanged", j, i, 1.0, 1.0))

    # 2. greedy one-to-one matching on cosine similarity
    p_idx, c_idx = sorted(free_prior), sorted(free_current)
    if p_idx and c_idx:
        sims = similarity_matrix([current[j] for j in c_idx], [prior[i] for i in p_idx], embedder)
        for row, col in _greedy_pairs(sims, settings.modified_threshold):
            j, i = c_idx[row], p_idx[col]
            sim = float(sims[row, col])
            fuzzy, longest_edit = compare_words(prior[i], current[j])
            unchanged = (
                sim >= settings.unchanged_threshold
                and fuzzy >= settings.unchanged_min_fuzzy
                and longest_edit <= settings.unchanged_max_edit_words
                and not critical_words_changed(prior[i], current[j])
            )
            changes.append(UnitChange("unchanged" if unchanged else "modified", j, i, sim, fuzzy))
            free_prior.discard(i)
            free_current.discard(j)

    # 3. leftovers
    changes += [UnitChange("added", j, None, None, None) for j in sorted(free_current)]
    changes += [UnitChange("removed", None, i, None, None) for i in sorted(free_prior)]
    return sorted(changes, key=_sort_key)


def similarity_matrix(current: list[str], prior: list[str], embedder: Embedder) -> np.ndarray:
    vectors = embedder.embed(current + prior)
    return vectors[: len(current)] @ vectors[len(current) :].T


def word_ratio(a: str, b: str) -> float:
    """difflib ratio over words (not characters): fast enough for long paragraphs."""
    return compare_words(a, b)[0]


@lru_cache(maxsize=4096)
def compare_words(a: str, b: str) -> tuple[float, int]:
    """(similarity ratio, length in words of the longest single edit)."""
    matcher = difflib.SequenceMatcher(None, a.split(), b.split(), autojunk=False)
    longest = max(
        (max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in matcher.get_opcodes() if op != "equal"),
        default=0,
    )
    return matcher.ratio(), longest


def critical_words_changed(a: str, b: str) -> bool:
    """True if a number or a negation word appears a different number of times."""

    def critical(text: str) -> list[str]:
        tokens = _TOKEN.findall(text.lower())
        return sorted(t for t in tokens if t in NEGATIONS or t.endswith("n't") or t[0].isdigit())

    return critical(a) != critical(b)


def _greedy_pairs(sims: np.ndarray, threshold: float) -> list[tuple[int, int]]:
    rows, cols = np.nonzero(sims >= threshold)
    order = np.argsort(-sims[rows, cols], kind="stable")
    used_rows: set[int] = set()
    used_cols: set[int] = set()
    pairs = []
    for k in order:
        r, c = int(rows[k]), int(cols[k])
        if r not in used_rows and c not in used_cols:
            pairs.append((r, c))
            used_rows.add(r)
            used_cols.add(c)
    return pairs


def _sort_key(change: UnitChange) -> tuple[int, int]:
    if change.current_index is not None:
        return (0, change.current_index)
    return (1, change.prior_index or 0)
