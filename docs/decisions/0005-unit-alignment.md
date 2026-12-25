# 0005: Aligning risk units across years

**Status:** accepted (Week 3)

## Problem
Decide for each risk factor whether it is unchanged, modified, added or removed, when
companies reorder risks, reword them, and occasionally split or merge them.

## Options
1. Positional diff (difflib over the section): breaks completely on reordering.
2. Optimal assignment (Hungarian algorithm, `scipy.optimize.linear_sum_assignment`):
   maximizes total similarity but can pair weak matches to raise the total.
3. **Exact-match pass + greedy one-to-one matching on cosine similarity**, plus a
   text-level check for "unchanged".

## Choice
- Normalize text (lowercase words only) and match identical units first. This is cheap
  but covers fewer units than expected (see the full run below).
- Embed the rest (sentence-transformers locally; a hashing embedder for tests and
  ablations), then pair greedily from highest similarity down while sim >= 0.75.
- "Unchanged" needs cosine >= 0.97 **and** word-level difflib ratio >= 0.95, because
  embeddings can score "will" vs "will not" or a changed number as almost identical.
- The tests showed that even the word ratio is not enough: one inserted "not" in a
  15-word sentence still scores 0.97. So a pair is also `modified` whenever a number or
  a negation word ("not", "no", "never", "without", ...) was added or removed.
- Thresholds live in `config/settings.yaml`; an `alignment_version` hash of embedder +
  thresholds is stored, so changing them re-aligns automatically.
- Section score: cosine of word-count vectors (Lazy Prices) plus `pct_changed`.

## Revised after the first live run (AAPL and JPM, 10 filings)
- `pct_changed` first counted a modified unit as 100% changed, so any edit to a long risk
  factor inflated the score (Apple FY2025 read 89%). A modified unit now counts by its
  edited share, `1 - word ratio`.
- JPMorgan restyled its name from "JPMorgan Chase" to "JPMorganChase" in the FY2024 10-K,
  which made 40 of 44 units look modified. `alignment.name_aliases` in the config maps the
  old name to the new one for comparison only; the stored text is unchanged.

## Revised after the first full run (30 companies, 118 comparisons)
- Exact matches were expected to cover most units. They did not: about a third were unchanged
  and more than half were modified, many of them by small edits. The LLM filter saves less than planned.
- Pairs are built from consecutive filings. If last year's extraction failed, the pair is
  skipped instead of silently comparing against the year before.
- The parser version is now part of `alignment_version`. Before that, a parser fix changed
  the units but left the old comparisons in place.

## Result
- Unit tests: reordering, rewording, added/removed, the "not" trap, greedy one-to-one.
- Known limitation: a split shows as modified + added. Many-to-one matching is a
  listed improvement.
- Accuracy, per-class F1 and the threshold sweep come from `eval/run_eval.py` on hand
  labels. **Not measured yet** on
  real pairs; a benchmark with known edits is described in decision 0008, which also
  changed the matching threshold to 0.70 and added a limit on the longest edit.
