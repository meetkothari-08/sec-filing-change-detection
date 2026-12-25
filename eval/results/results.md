# Evaluation results

Generated 2026-12-25T00:40:55+00:00 by `eval/run_eval.py`. Embedder `sentence-transformers/all-MiniLM-L6-v2`, configured prompt `classify_change_v1` and model `claude-opus-5-5`. Labeled pairs: 0 (0 units).

## Section extraction
Success rate: **99.3%** of 150 sections. By status: {'ok': 149, 'low_confidence': 1}. By sector: banks 98.7% (74/75), tech 100.0% (75/75)

## Change-type detection
_Not measured: no labeled pairs in eval/labels/ (use the labeling app)._

## Threshold sweep (ablation)
_Not measured: no labeled pairs._

## Materiality (embeddings-only vs embeddings + LLM)
_Not measured: no units with materiality labels._

## Financial extraction (spot checks)
_Not measured: financial_spot_checks.csv not found (hand-copy values from filed statements)._

## Cost
Units filtered before the LLM (unchanged): **37.7%** of 4167.
_Not measured: no LLM labels yet._

## Throughput
- detect: 244 items in 753s over 4 runs (1166.274 per hour)
- ingest: 150 items in 101s over 5 runs (5322.552 per hour)
- parse: 460 items in 612s over 7 runs (2706.917 per hour)
- filing-to-alert median: 0.470 hours (measured from filing discovery to alert creation)
