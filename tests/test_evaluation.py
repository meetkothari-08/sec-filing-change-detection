import random

import lxml.html
import pytest

from secdelta.config import AlignmentSettings
from secdelta.detect.alerts import AlertRule, Signal, SignalSpec, evaluate_rule
from secdelta.detect.alignment import align_units
from secdelta.detect.embeddings import HashingEmbedder
from secdelta.evaluation.benchmark import EDITS, build_case, score
from secdelta.evaluation.document_checks import (
    linked_section_text,
    matches_print,
    printed_values,
    word_overlap,
)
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
            "benchmark": nm,
            "documents": nm,
            "alignment": nm,
            "sweep": nm,
            "materiality": nm,
            "financials": nm,
            "cost": nm,
            "throughput": nm,
        }
    )
    assert md.count("Not measured: no labels") == 9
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


# ---- label-free checks ---------------------------------------------------------------

TOPICS = ["chips", "loans", "hackers", "tariffs", "lawsuits", "hiring", "storms", "patents"]
PRIOR = [
    f"Risk about {t}. In 2024 {t} could hurt sales of {t}. We rely on {t}. Our {t} may fail."
    for t in TOPICS
]


def test_every_edit_changes_the_text():
    for name, edit in EDITS.items():
        assert edit(PRIOR[0], random.Random(1), PRIOR[1]) != PRIOR[0], name


def test_benchmark_case_answers_match_the_texts():
    case = build_case("X", PRIOR, ["A risk from a peer company."], random.Random(3))
    for text, (kind, prior_index, _) in zip(case.current, case.gold, strict=True):
        if kind == "unchanged":
            assert text == PRIOR[prior_index]
        elif kind == "modified":
            assert text != PRIOR[prior_index]
        else:
            assert prior_index is None
    kept = {i for _, i, _ in case.gold if i is not None}
    assert kept | case.removed == set(range(len(PRIOR)))
    assert not kept & case.removed


def test_score_is_perfect_for_untouched_pairs_and_counts_false_alarms():
    case = build_case("X", PRIOR, ["Unrelated peer text here."], random.Random(3))
    cfg = AlignmentSettings()
    good = score([case], lambda c: align_units(c.prior, c.current, HashingEmbedder(), cfg))
    blind = score(
        [case], lambda c: align_units(["zzz"] * len(PRIOR), c.current, HashingEmbedder(), cfg)
    )
    assert good["per_class"]["unchanged"]["recall"] == 1.0
    assert blind["accuracy"] < good["accuracy"]


def test_whole_new_sentence_in_long_risk_factor_is_modified():
    long_text = " ".join(f"Word{i} is part of a very long risk factor." for i in range(60))
    longer = long_text + " We now also face a new and serious threat from regulators."
    [change] = align_units([long_text], [longer], HashingEmbedder(), AlignmentSettings())
    assert change.change_type == "modified"


def test_linked_section_is_text_between_toc_anchors():
    html = (
        '<div><a href="#rf">Risk Factors</a><a href="#us">Unresolved Staff Comments</a>'
        '<div id="rf">Risk Factors</div><p>We may fail.</p><div id="us">Item 1B</div>'
        "<p>None</p></div>"
    )
    text = linked_section_text(html, lxml.html.fromstring(html))
    assert "We may fail." in text and "None" not in text
    assert word_overlap("we may fail", "we may fail badly") == (1.0, 0.75)


def test_printed_values_use_the_right_statement_and_year():
    def table(*rows):
        cells = ("".join(f"<td>{c}</td>" for c in row) for row in rows)
        return "<table>" + "".join(f"<tr>{r}</tr>" for r in cells) + "</table>"

    segment = table(["", "2025", "2024"], ["Net income", "111", "112"])
    income = table(
        ["", "2024", "2025"],  # oldest year first
        ["Total revenue", "$", "5,000", "$", "6,000"],
        ["Net income", "900", "(1,000)"],
        ["Diluted", "1.10", "(1.20)"],
    )
    values = printed_values(lxml.html.fromstring(f"<div>{segment}{income}</div>"), 2025)
    assert values == {"revenue": 6000.0, "net_income": -1000.0}
    assert matches_print(6_000_000_000, 6000.0)
    assert not matches_print(6_100_000_000, 6000.0)
