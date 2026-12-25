# Evaluation results

Generated 2026-12-25T01:02:14+00:00 by `eval/run_eval.py`. Embedder `sentence-transformers/all-MiniLM-L6-v2`, configured prompt `classify_change_v1` and model `claude-opus-5-5`. Labeled pairs: 0 (0 units).

## Section extraction
Success rate: **99.3%** of 150 sections. By status: {'ok': 149, 'low_confidence': 1}. By sector: banks 98.7% (74/75), tech 100.0% (75/75)

## Change detection on controlled edits
Real risk factors with known edits, so the right answers are known without labels. Artificial edits are not the same as real year-over-year pairs. Scores are for the 15 test companies; the threshold sweep used the other 15.

| method | accuracy | macro F1 | right prior unit |
|---|---|---|---|
| full method | 93.9% | 0.937 | 97.2% |
| cosine only (no text checks) | 75.1% | 0.792 | 97.2% |
| word counts instead of embeddings | 88.4% | 0.887 | 91.9% |

Full method, 554 units:

| class | precision | recall | F1 | support |
|---|---|---|---|---|
| unchanged | 0.990 | 1.000 | 0.995 | 194 |
| modified | 0.970 | 0.955 | 0.962 | 200 |
| added | 0.904 | 0.917 | 0.910 | 72 |
| removed | 0.873 | 0.885 | 0.879 | 78 |

| edit | n | detected |
|---|---|---|
| half rewritten | 47 | 87.2% |
| negation added | 49 | 100.0% |
| number changed | 14 | 100.0% |
| sentence deleted | 39 | 97.4% |
| sentence inserted | 51 | 96.1% |

Matching threshold sweep, macro F1 on dev companies: 0.60: 0.899, 0.65: 0.926, 0.70: 0.940, 0.75: 0.923, 0.80: 0.885, 0.85: 0.835, 0.90: 0.797. Configured: 0.70.

## Section boundaries and financials checked against the filings
- **Boundaries:** 106 of 150 filings link their table of contents to the section. The extracted text agrees with the linked text (at least 95% of words both ways) in **105 (99.1%)**. Mean precision 99.8%, mean recall 99.3%.
- **Financials:** **901 of 939 (96.0%)** stored values equal the number printed in the filing, found by row label. A miss can also mean the check read the wrong table. gross_profit 45/45, inventory 41/41, net_income 115/129, operating_cash_flow 120/129, operating_income 64/65, revenue 116/125, rnd_expense 50/55, stockholders_equity 114/114, total_assets 124/124, total_liabilities 112/112.

## Change-type detection on hand labels
_Not measured: no labeled pairs in eval/labels/ (use the labeling app)._

## Threshold sweep (ablation)
_Not measured: no labeled pairs._

## Materiality (embeddings-only vs embeddings + LLM)
_Not measured: no units with materiality labels._

## Financial extraction (spot checks)
_Not measured: financial_spot_checks.csv not found (hand-copy values from filed statements)._

## Cost
Units filtered before the LLM (unchanged): **33.1%** of 4138.
_Not measured: no LLM labels yet._

## Throughput
- detect: 118 items in 264s (1,608 per hour, largest run)
- ingest: 135 items in 80s (6,106 per hour, largest run)
- parse: 150 items in 73s (7,366 per hour, largest run)
- filing-to-alert median: 0.470 hours (measured from filing discovery to alert creation)
