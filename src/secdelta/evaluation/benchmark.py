"""Controlled-edit benchmark: measure change detection without hand labels.

Take the real risk factors of one filing as "last year", then build "this year" from them
with known edits, so the right answer for every unit is known by construction:

- unchanged   left alone
- modified    one of EDITS below, from a single changed number to replacing half the text
- removed     left out of this year's list
- added       a real risk factor from another company in the same sector. These are hard:
              peers write about the same topics (cyber attacks, regulation) in similar words.

The order is shuffled too. This tests the matching and labeling logic on real text, but the
edits are artificial: it does not replace labels on real year-over-year pairs.

Companies are split into a dev half (threshold sweep) and a test half (reported scores), so
the reported scores are not tuned on the same text.
"""

import random
import re
from collections.abc import Callable
from dataclasses import dataclass

from secdelta.config import AlignmentSettings
from secdelta.detect.alignment import UnitChange, align_units
from secdelta.detect.embeddings import Embedder
from secdelta.evaluation.metrics import accuracy, macro_f1, per_class_prf
from secdelta.parse.units import normalize_for_hash

CHANGE_TYPES = ["unchanged", "modified", "added", "removed"]
SEED = 20261224
SHARES = {"unchanged": 0.40, "modified": 0.45, "removed": 0.15}
ADDED_SHARE = 0.15  # relative to the number of prior units
SWEEP_MODIFIED = [0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90]
MIN_UNITS = 5
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")
_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
_MODAL = re.compile(r"\b(could|may|will|would|can)\b(?! not)")


@dataclass(frozen=True)
class Case:
    """One synthetic year-over-year pair with its known answers."""

    ticker: str
    prior: list[str]
    current: list[str]
    gold: list[tuple[str, int | None, str]]  # per current unit: type, prior index, edit name
    removed: set[int]


# ---- edits: each returns the new text, or None if it does not apply ----------------------


def _change_number(text: str, rng: random.Random, donor: str) -> str | None:
    numbers = list(_NUMBER.finditer(text))
    if not numbers:
        return None
    m = rng.choice(numbers)
    return f"{text[: m.start()]}{float(m[0]) + 1:g}{text[m.end() :]}"


def _add_negation(text: str, rng: random.Random, donor: str) -> str | None:
    modals = list(_MODAL.finditer(text))
    if not modals:
        return None
    m = rng.choice(modals)
    return f"{text[: m.end()]} not{text[m.end() :]}"


def _delete_sentence(text: str, rng: random.Random, donor: str) -> str | None:
    sentences = _SENTENCE_END.split(text)
    if len(sentences) < 3:
        return None
    del sentences[rng.randrange(1, len(sentences))]
    return " ".join(sentences)


def _insert_sentence(text: str, rng: random.Random, donor: str) -> str | None:
    sentences, new = _SENTENCE_END.split(text), _SENTENCE_END.split(donor)
    sentences.insert(rng.randrange(1, len(sentences) + 1), rng.choice(new))
    return " ".join(sentences)


def _rewrite_half(text: str, rng: random.Random, donor: str) -> str | None:
    """Keep the heading sentence, swap half of the rest for text about another risk."""
    sentences, new = _SENTENCE_END.split(text), _SENTENCE_END.split(donor)
    if len(sentences) < 4:
        return None
    for i in rng.sample(range(1, len(sentences)), k=len(sentences) // 2):
        sentences[i] = rng.choice(new)
    return " ".join(sentences)


EDITS: dict[str, Callable[[str, random.Random, str], str | None]] = {
    "number changed": _change_number,
    "negation added": _add_negation,
    "sentence deleted": _delete_sentence,
    "sentence inserted": _insert_sentence,
    "half rewritten": _rewrite_half,
}


def build_case(ticker: str, prior: list[str], peers: list[str], rng: random.Random) -> Case:
    current: list[tuple[str, tuple[str, int | None, str]]] = []
    removed: set[int] = set()
    for i, text in enumerate(prior):
        kind = rng.choices(list(SHARES), weights=list(SHARES.values()))[0]
        if kind == "removed":
            removed.add(i)
            continue
        if kind == "modified":
            names = list(EDITS)
            rng.shuffle(names)
            for name in names:
                edited = EDITS[name](text, rng, rng.choice(prior))
                if edited and normalize_for_hash(edited) != normalize_for_hash(text):
                    current.append((edited, ("modified", i, name)))
                    break
            else:
                current.append((text, ("unchanged", i, "")))
            continue
        current.append((text, ("unchanged", i, "")))
    n_added = min(len(peers), max(1, round(ADDED_SHARE * len(prior))))
    current += [(text, ("added", None, "")) for text in rng.sample(peers, n_added)]
    rng.shuffle(current)
    return Case(ticker, prior, [t for t, _ in current], [g for _, g in current], removed)


def build_cases(con) -> list[Case]:
    """One case per company, from its latest filing with heading-level risk factors."""
    rows = con.execute(
        """
        WITH latest AS (
            SELECT f.ticker, s.accession FROM silver_sections s
            JOIN filing_index f USING (accession)
            WHERE s.section = '1A' AND s.status = 'ok' AND s.split_method = 'heading'
            QUALIFY ROW_NUMBER() OVER (PARTITION BY f.cik ORDER BY f.filing_date DESC) = 1
        )
        SELECT l.ticker, c.sector, u.unit_text
        FROM latest l JOIN silver_companies c ON c.ticker = l.ticker
        JOIN silver_risk_units u ON u.accession = l.accession AND u.section = '1A'
        ORDER BY l.ticker, u.unit_index
        """
    ).fetchall()
    units: dict[str, list[str]] = {}
    sectors: dict[str, str] = {}
    for ticker, sector, text in rows:
        units.setdefault(ticker, []).append(text)
        sectors[ticker] = sector
    cases = []
    for ticker, prior in units.items():
        peers = [
            t
            for o, texts in units.items()
            if o != ticker and sectors[o] == sectors[ticker]
            for t in texts
        ]
        if len(prior) >= MIN_UNITS and peers:
            cases.append(build_case(ticker, prior, peers, random.Random(f"{SEED}-{ticker}")))
    return cases


# ---- scoring ---------------------------------------------------------------------------

Method = Callable[[Case], list[UnitChange]]


def _cosine_only(changes: list[UnitChange], threshold: float) -> list[UnitChange]:
    """Ablation: label matched pairs by cosine alone, without the text-level checks."""
    return [
        UnitChange(
            "unchanged" if c.similarity >= threshold else "modified",
            c.current_index,
            c.prior_index,
            c.similarity,
            c.fuzzy_ratio,
        )
        if c.similarity is not None
        else c
        for c in changes
    ]


def score(cases: list[Case], method: Method) -> dict:
    gold: list[str] = []
    pred: list[str] = []
    by_edit: dict[str, list[bool]] = {}
    pairs = pairs_ok = 0
    for case in cases:
        changes = method(case)
        by_current = {c.current_index: c for c in changes if c.current_index is not None}
        for j, (kind, prior_index, edit) in enumerate(case.gold):
            change = by_current[j]
            gold.append(kind)
            pred.append(change.change_type)
            if prior_index is not None:
                pairs += 1
                pairs_ok += int(change.prior_index == prior_index)
            if edit:
                by_edit.setdefault(edit, []).append(change.change_type == "modified")
        predicted_removed = {c.prior_index for c in changes if c.change_type == "removed"}
        for i in case.removed | predicted_removed:
            # "kept" = still in this year's filing, so a "removed" prediction is a false alarm
            gold.append("removed" if i in case.removed else "kept")
            pred.append("removed" if i in predicted_removed else "matched")
    prf = per_class_prf(gold, pred, CHANGE_TYPES)
    return {
        "n_units": len(gold),
        "accuracy": accuracy(gold, pred),
        "macro_f1": macro_f1(prf),
        "per_class": prf,
        "pairing_accuracy": pairs_ok / pairs if pairs else None,
        "recall_by_edit": {k: {"n": len(v), "recall": sum(v) / len(v)} for k, v in by_edit.items()},
    }


def run_benchmark(
    con, embedder: Embedder, baseline: Embedder, cfg: AlignmentSettings
) -> dict | None:
    cases = build_cases(con)
    if len(cases) < 2:
        return None
    dev, test = cases[::2], cases[1::2]

    def full(case: Case) -> list[UnitChange]:
        return align_units(case.prior, case.current, embedder, cfg)

    methods: dict[str, Method] = {
        "full method": full,
        "cosine only (no text checks)": lambda c: _cosine_only(full(c), cfg.unchanged_threshold),
        "word counts instead of embeddings": lambda c: align_units(
            c.prior, c.current, baseline, cfg
        ),
    }
    sweep = []
    for threshold in SWEEP_MODIFIED:
        trial = cfg.model_copy(update={"modified_threshold": threshold})
        s = score(dev, lambda c, t=trial: align_units(c.prior, c.current, embedder, t))
        sweep.append({"modified_threshold": threshold, "macro_f1": s["macro_f1"]})
    return {
        "seed": SEED,
        "dev_companies": [c.ticker for c in dev],
        "test_companies": [c.ticker for c in test],
        "test": {name: score(test, method) for name, method in methods.items()},
        "dev_sweep": sweep,
        "configured_threshold": cfg.modified_threshold,
    }
