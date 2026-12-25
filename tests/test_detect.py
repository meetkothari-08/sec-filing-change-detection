import json

import numpy as np
import pytest

from secdelta.config import AlignmentSettings, LLMSettings
from secdelta.detect.alignment import align_units, alignment_version, word_ratio
from secdelta.detect.classifier import ChangeClassifier, ClassificationError, evidence_is_verbatim
from secdelta.detect.embeddings import HashingEmbedder
from secdelta.detect.scoring import cosine_tf, score_section
from secdelta.llm.cache import LLMCache
from secdelta.llm.provider import FakeProvider
from secdelta.storage.warehouse import Warehouse

EMB = HashingEmbedder(2048)
CFG = AlignmentSettings(unchanged_threshold=0.97, modified_threshold=0.5, unchanged_min_fuzzy=0.95)

A = "Cyber attacks on our systems could disrupt operations and expose customer data to theft."
B = "Changes in interest rates could raise our borrowing costs and reduce demand for loans."
C = "We rely on a small number of suppliers for key components used in our products."
C2 = C + " Recent export restrictions have reduced the number of qualified suppliers further."
D = "New climate disclosure rules may increase our compliance costs significantly over time."


def types(changes):
    return sorted((c.change_type, c.current_index, c.prior_index) for c in changes)


# ---- embeddings ----------------------------------------------------------------------


def test_hashing_embedder_is_normalized_and_deterministic():
    v1, v2 = EMB.embed([A, A]), EMB.embed([A])
    assert np.allclose(np.linalg.norm(v1, axis=1), 1.0)
    assert np.allclose(v1[0], v2[0])
    sims = EMB.embed([A, C, C2]) @ EMB.embed([A, C, C2]).T
    assert sims[1, 2] > sims[0, 1]  # C and its edited version are closer than A and C


# ---- alignment -----------------------------------------------------------------------


def test_reordered_units_are_unchanged():
    changes = align_units([A, B, C], [C, A, B], EMB, CFG)
    assert types(changes) == [("unchanged", 0, 2), ("unchanged", 1, 0), ("unchanged", 2, 1)]


def test_edited_unit_is_modified_new_is_added_dropped_is_removed():
    changes = align_units([A, B, C], [A, C2, D], EMB, CFG)
    assert types(changes) == [
        ("added", 2, None),
        ("modified", 1, 2),
        ("removed", None, 1),
        ("unchanged", 0, 0),
    ]


def test_small_word_change_is_not_unchanged_even_if_embeddings_agree():
    negated = A.replace("could disrupt", "could not disrupt")
    loose = CFG.model_copy(update={"unchanged_threshold": 0.80})
    [change] = align_units([A], [negated], EMB, loose)
    assert change.similarity > 0.8
    assert change.change_type == "modified"  # caught by the fuzzy text check


def test_matching_is_one_to_one():
    changes = align_units([A], [A, A + " Also more."], EMB, CFG)
    assert sum(1 for c in changes if c.prior_index == 0) == 1
    assert {c.change_type for c in changes} == {"unchanged", "added"}


def test_empty_prior_means_everything_added():
    assert [c.change_type for c in align_units([], [A, B], EMB, CFG)] == ["added", "added"]


def test_alignment_version_changes_with_thresholds():
    other = CFG.model_copy(update={"modified_threshold": 0.6})
    assert alignment_version(CFG, EMB.name) != alignment_version(other, EMB.name)


def test_threshold_order_is_validated():
    with pytest.raises(ValueError):
        AlignmentSettings(unchanged_threshold=0.7, modified_threshold=0.8)


# ---- scoring -------------------------------------------------------------------------


def test_section_score_counts_and_pct_changed():
    prior, current = [A, B, C], [A, C2, D]
    score = score_section(prior, current, align_units(prior, current, EMB, CFG))
    assert (score.n_unchanged, score.n_modified, score.n_added, score.n_removed) == (1, 1, 1, 1)
    edited = 1 - word_ratio(C, C2)  # a modified unit counts only by its edited share
    expected = (len(C2) * edited + len(D)) / (len(A) + len(C2) + len(D))
    assert score.pct_changed == pytest.approx(expected)
    assert 0 < score.similarity < 1


def test_identical_sections_have_similarity_one():
    assert cosine_tf(A + B, A + B) == pytest.approx(1.0)


# ---- classifier ----------------------------------------------------------------------


def label(**overrides):
    base = {
        "change_type": "modified",
        "category": "supply_chain",
        "summary": "Adds export limits.",
        "materiality": "medium",
        "evidence_old": None,
        "evidence_new": "Recent export restrictions have reduced",
    }
    return {**base, **overrides}


@pytest.fixture
def warehouse(tmp_path):
    wh = Warehouse(tmp_path / "wh.duckdb")
    yield wh
    wh.close()


def make_classifier(warehouse, responses):
    provider = FakeProvider(responses)
    return ChangeClassifier(provider, LLMCache(warehouse.con), LLMSettings()), provider


def test_valid_label_with_verbatim_evidence(warehouse):
    clf, _ = make_classifier(warehouse, [label()])
    result = clf.classify("modified", C, C2)
    assert result.label.category == "supply_chain"
    assert result.evidence_verified
    assert not result.from_cache


def test_invented_quote_is_flagged(warehouse):
    clf, _ = make_classifier(warehouse, [label(evidence_new="Export bans doubled our costs")])
    assert not clf.classify("modified", C, C2).evidence_verified


def test_invalid_output_is_retried_once(warehouse):
    clf, provider = make_classifier(warehouse, [label(category="not_a_category"), label()])
    assert clf.classify("modified", C, C2).label.category == "supply_chain"
    assert len(provider.calls) == 2


def test_gives_up_after_two_invalid_outputs(warehouse):
    clf, _ = make_classifier(warehouse, [label(materiality="huge"), label(materiality="huge")])
    with pytest.raises(ClassificationError):
        clf.classify("modified", C, C2)


def test_aligner_change_type_overrides_model(warehouse):
    clf, _ = make_classifier(warehouse, [label(change_type="added")])
    assert clf.classify("modified", C, C2).label.change_type == "modified"


def test_second_call_is_served_from_cache(warehouse):
    clf, provider = make_classifier(warehouse, [label()])
    clf.classify("modified", C, C2)
    again = clf.classify("modified", C, C2)
    assert again.from_cache
    assert len(provider.calls) == 1


def test_prompt_and_input_reach_the_provider(warehouse):
    clf, provider = make_classifier(warehouse, [label()])
    clf.classify("modified", C, C2)
    system, user = provider.calls[0]
    assert "materiality" in system
    assert json.loads(user) == {"change_type": "modified", "prior_text": C, "current_text": C2}


@pytest.mark.parametrize(
    "quote,source,ok",
    [
        (None, None, True),
        ("export  restrictions", "recent export restrictions apply", True),  # spacing only
        ("export restriction!", "recent export restrictions apply", False),
        ("anything", None, False),
        ("   ", "text", False),
    ],
)
def test_evidence_check(quote, source, ok):
    assert evidence_is_verbatim(quote, source) is ok


def test_changed_number_is_modified():
    old = "We had 12 data centers at year end, located in four countries."
    new = "We had 15 data centers at year end, located in four countries."
    loose = CFG.model_copy(update={"unchanged_threshold": 0.5, "unchanged_min_fuzzy": 0.5})
    [change] = align_units([old], [new], EMB, loose)
    assert change.change_type == "modified"


def test_company_rename_is_not_a_change():
    old = "JPMorgan Chase could suffer losses if the value of JPMorgan Chase collateral declines."
    new = old.replace("JPMorgan Chase", "JPMorganChase")
    aliased = CFG.model_copy(update={"name_aliases": {"JPMorgan Chase": "JPMorganChase"}})
    assert [c.change_type for c in align_units([old], [new], EMB, aliased)] == ["unchanged"]
    assert alignment_version(CFG, EMB.name) != alignment_version(aliased, EMB.name)
