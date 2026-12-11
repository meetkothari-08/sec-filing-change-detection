"""Plain classification metrics (no sklearn needed; easy to read and explain)."""

from collections import Counter
from collections.abc import Sequence


def confusion(gold: Sequence[str], pred: Sequence[str], labels: Sequence[str]) -> dict:
    """{gold_label: {pred_label: count}} including zero cells, for a readable table."""
    counts = Counter(zip(gold, pred, strict=True))
    return {g: {p: counts[(g, p)] for p in labels} for g in labels}


def per_class_prf(gold: Sequence[str], pred: Sequence[str], labels: Sequence[str]) -> dict:
    out = {}
    for label in labels:
        tp = sum(1 for g, p in zip(gold, pred, strict=True) if g == label and p == label)
        fp = sum(1 for g, p in zip(gold, pred, strict=True) if g != label and p == label)
        fn = sum(1 for g, p in zip(gold, pred, strict=True) if g == label and p != label)
        precision = tp / (tp + fp) if tp + fp else None
        recall = tp / (tp + fn) if tp + fn else None
        f1 = (
            2 * precision * recall / (precision + recall)
            if precision is not None and recall is not None and precision + recall
            else None
        )
        out[label] = {"precision": precision, "recall": recall, "f1": f1, "support": tp + fn}
    return out


def accuracy(gold: Sequence[str], pred: Sequence[str]) -> float | None:
    if not gold:
        return None
    return sum(1 for g, p in zip(gold, pred, strict=True) if g == p) / len(gold)


def macro_f1(prf: dict) -> float | None:
    scores = [v["f1"] for v in prf.values() if v["support"] and v["f1"] is not None]
    supported = [v for v in prf.values() if v["support"]]
    if not supported:
        return None
    # A supported class with undefined F1 (no correct predictions) counts as 0.
    return (sum(scores) + 0.0 * (len(supported) - len(scores))) / len(supported)


def cohen_kappa(gold: Sequence[str], pred: Sequence[str]) -> float | None:
    """Agreement corrected for chance; used for materiality labels."""
    n = len(gold)
    if n == 0:
        return None
    observed = accuracy(gold, pred) or 0.0
    g, p = Counter(gold), Counter(pred)
    expected = sum(g[k] * p[k] for k in set(g) | set(p)) / (n * n)
    return (observed - expected) / (1 - expected) if expected < 1 else None
