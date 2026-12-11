"""Streamlit app for hand-labeling filing pairs:  streamlit run eval/label_app.py

For one sampled pair it shows every current risk unit next to its most similar prior
unit, lets you set the change type (and optionally materiality), lists prior units so
you can mark the ones that were removed, and appends one JSONL line to
eval/labels/labels.jsonl. Already-labeled pairs are skipped.

Model suggestions are hidden by default: seeing the system's answer first biases the
labeler toward agreeing with it, which would inflate the measured accuracy.
"""

from pathlib import Path

import streamlit as st

from secdelta.config import load_settings
from secdelta.detect.alignment import align_units, similarity_matrix
from secdelta.detect.embeddings import make_embedder
from secdelta.evaluation.labels import PairLabel, UnitLabel, append_label, load_labels, sample_pairs
from secdelta.storage.warehouse import Warehouse

LABELS_DIR = Path(__file__).parent / "labels"
LABELS_FILE = LABELS_DIR / "labels.jsonl"
TYPES = ["unchanged", "modified", "added"]
MATERIALITY = ["(none)", "high", "medium", "low"]

st.set_page_config(page_title="SEC change labeling", layout="wide")


@st.cache_resource
def resources():
    settings = load_settings()
    return settings, Warehouse(settings.paths.warehouse), make_embedder(settings.embeddings)


settings, warehouse, embedder = resources()
con = warehouse.con


def units(accession: str) -> list[str]:
    return [
        r[0]
        for r in con.execute(
            "SELECT unit_text FROM silver_risk_units WHERE accession = ? AND section = '1A' "
            "ORDER BY unit_index",
            [accession],
        ).fetchall()
    ]


labeler = st.sidebar.text_input("Your initials", value="")
n_sample = st.sidebar.number_input("Sample size", 10, 300, 100)
show_suggestions = st.sidebar.checkbox("Show model suggestions", value=False)

done = (
    {(p.accession, p.prior_accession) for p in load_labels(LABELS_DIR)}
    if LABELS_DIR.exists()
    else set()
)
todo = [p for p in sample_pairs(con, int(n_sample)) if (p[0], p[1]) not in done]
st.sidebar.write(f"Labeled: {len(done)} · Remaining in sample: {len(todo)}")
if not todo:
    st.success("Nothing left to label in this sample.")
    st.stop()

accession, prior_accession, ticker, sector = todo[0]
st.header(f"{ticker} ({sector}) · {prior_accession} → {accession}")
prior, current = units(prior_accession), units(accession)
if not prior or not current:
    st.error("This pair has no units; it is skipped by the evaluation.")
    st.stop()

sims = similarity_matrix(current, prior, embedder)
suggested = {
    c.current_index: c
    for c in align_units(prior, current, embedder, settings.alignment)
    if c.current_index is not None
}

with st.form("label"):
    unit_labels: list[UnitLabel] = []
    matched_prior: set[int] = set()
    for j, text in enumerate(current):
        best = int(sims[j].argmax())
        cols = st.columns(2)
        cols[0].markdown(f"**Prior #{best}** (sim {sims[j, best]:.2f})")
        cols[0].caption(prior[best][:1500])
        cols[1].markdown(f"**Current #{j}**")
        cols[1].caption(text[:1500])
        default = suggested[j].change_type if show_suggestions and j in suggested else "unchanged"
        default = default if default in TYPES else "modified"
        c1, c2, c3 = st.columns([2, 1, 1])
        change = c1.radio("Change", TYPES, index=TYPES.index(default), key=f"t{j}", horizontal=True)
        prior_idx = c2.number_input("Matches prior #", 0, len(prior) - 1, best, key=f"p{j}")
        materiality = c3.selectbox("Materiality", MATERIALITY, key=f"m{j}")
        mat = None if materiality == "(none)" else materiality
        if change == "added":
            unit_labels.append(
                UnitLabel(current_index=j, prior_index=None, change_type="added", materiality=mat)
            )
        else:
            matched_prior.add(int(prior_idx))
            unit_labels.append(
                UnitLabel(
                    current_index=j, prior_index=int(prior_idx), change_type=change, materiality=mat
                )
            )
        st.divider()

    st.subheader("Prior units not matched above")
    for i, text in enumerate(prior):
        if i in matched_prior:
            continue
        if st.checkbox(f"Prior #{i} was removed", key=f"r{i}", value=True):
            unit_labels.append(UnitLabel(current_index=None, prior_index=i, change_type="removed"))
        st.caption(text[:800])

    if st.form_submit_button("Save labels for this pair"):
        if not labeler:
            st.error("Enter your initials in the sidebar first.")
        else:
            append_label(
                LABELS_FILE,
                PairLabel(
                    accession=accession,
                    prior_accession=prior_accession,
                    section="1A",
                    labeler=labeler,
                    units=unit_labels,
                ),
            )
            st.success("Saved.")
            st.rerun()
