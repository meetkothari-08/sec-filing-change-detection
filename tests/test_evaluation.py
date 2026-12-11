import pytest

from secdelta.detect.alerts import AlertRule, Signal, SignalSpec, evaluate_rule
from secdelta.evaluation.labels import PairLabel, UnitLabel
from secdelta.evaluation.metrics import accuracy, cohen_kappa, confusion, macro_f1, per_class_prf
from secdelta.evaluation.runner import not_measured, render_markdown


def test_per_class_precision_recall_f1():
    gold = ["added", "added", "modified", "unchanged"]
    pred = ["added", "modified", "modified", "unchanged"]
    prf = per_class_prf(gold, pred, ["added", "modified", "unchanged", "removed"])
    assert prf["added"] == {
        "precision": 1.0,
        "recall": 0.5,
        "f1": pytest.approx(2 / 3),
        "support": 2,
    }
    assert prf["modified"]["precision"] == 0.5
    assert prf["removed"]["support"] == 0
    assert accuracy(gold, pred) == 0.75
    assert macro_f1(prf) == pytest.approx((2 / 3 + 2 / 3 + 1.0) / 3)


def test_confusion_matrix_includes_zero_cells():
    table = confusion(["a", "b"], ["a", "a"], ["a", "b"])
    assert table == {"a": {"a": 1, "b": 0}, "b": {"a": 1, "b": 0}}


def test_cohen_kappa_perfect_and_chance():
    assert cohen_kappa(["h", "l", "m"], ["h", "l", "m"]) == pytest.approx(1.0)
    assert cohen_kappa(["h", "l", "h", "l"], ["h", "h", "l", "l"]) == pytest.approx(0.0)


def test_unit_label_consistency_rules():
    with pytest.raises(ValueError):
        UnitLabel(current_index=None, prior_index=1, change_type="added")
    with pytest.raises(ValueError):
        UnitLabel(current_index=1, prior_index=None, change_type="modified")
    PairLabel(
        accession="a",
        prior_accession="b",
        units=[UnitLabel(current_index=None, prior_index=2, change_type="removed")],
    )


def test_report_says_not_measured_instead_of_numbers():
    nm = not_measured("no labels")
    md = render_markdown(
        {
            "generated_at": "2026-12-11T00:00:00",
            "config": {
                "embedder": "hashing-4096",
                "prompt_version": "v1",
                "llm_model": "m",
                "n_labeled_pairs": 0,
                "n_labeled_units": 0,
            },
            "extraction": nm,
            "alignment": nm,
            "sweep": nm,
            "materiality": nm,
            "financials": nm,
            "cost": nm,
            "throughput": nm,
        }
    )
    assert md.count("Not measured: no labels") == 7
    assert "%" not in md


# ---- alert window logic ----------------------------------------------------------------

RULE = AlertRule(
    name="liquidity_stress",
    severity="high",
    window_days=120,
    min_signals=2,
    signals=[
        SignalSpec(type="text_change"),
        SignalSpec(type="financial"),
        SignalSpec(type="event"),
    ],
)


def sig(kind, day, accession="x", cik="1"):
    from datetime import date

    return Signal(kind, cik, date.fromisoformat(day), accession, "detail")


def test_alert_fires_when_two_kinds_fall_in_window():
    fired = evaluate_rule(RULE, [sig(0, "2025-01-10", "a1"), sig(2, "2025-03-01", "e1")])
    assert len(fired) == 1
    anchor, window = fired[0]
    assert anchor.accession == "e1" and len(window) == 2


def test_no_alert_when_signals_are_too_far_apart():
    assert evaluate_rule(RULE, [sig(0, "2024-01-10"), sig(2, "2025-03-01")]) == []


def test_same_kind_twice_does_not_count_as_two_signals():
    assert evaluate_rule(RULE, [sig(0, "2025-01-10"), sig(0, "2025-02-10")]) == []


def test_signals_from_different_companies_do_not_combine():
    assert evaluate_rule(RULE, [sig(0, "2025-01-10", cik="1"), sig(2, "2025-02-01", cik="2")]) == []
