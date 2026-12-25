# SEC Filing Change Detection

A daily pipeline that ingests SEC EDGAR filings, detects **what changed** versus each
company's prior filing (risk-factor text, XBRL financials, 8-K events), and serves a ranked
feed of changes through a DuckDB/dbt warehouse, a Streamlit dashboard and a watchlist digest.
An optional LLM step labels each change with a category and materiality.

A 10-K runs to hundreds of pages and most of it repeats last year's text. This project
lines up each risk factor with the same one from the year before, so what is left to read
is what was added, removed or reworded. The idea comes from the "Lazy Prices" paper (Cohen,
Malloy & Nguyen, Journal of Finance 2020), which found that changes in filings carry
information investors tend to miss.

**Stack:** Python, DuckDB, dbt, sentence-transformers, Pydantic, Dagster, Streamlit, Docker,
GitHub Actions

![Company view](docs/images/company.png)

More: [full spec](docs/PROJECT_SPEC.md) · [design decisions](docs/decisions/) ·
[how to label the evaluation set](eval/labels/README.md)

## Architecture

```mermaid
flowchart LR
  SEC[(SEC EDGAR)] -->|User-Agent, 8 req/s, retries| B[Bronze<br/>raw HTML/JSON<br/>write-once]
  B --> P[Parse<br/>Item 1A, risk units,<br/>XBRL facts, 8-K items]
  P --> S[(Silver<br/>DuckDB)]
  S --> D[Detect<br/>embedding alignment,<br/>section scores]
  D -.->|optional, only changed units| L[LLM labels<br/>Pydantic + verbatim<br/>evidence + cache]
  L --> S
  S --> G[dbt gold<br/>star schema + tests]
  G --> A[Combined alerts]
  G --> UI[Streamlit dashboard]
  A --> DG[Digest<br/>file / Slack]
```

Daily order (Dagster schedule or `secdelta run-daily`):
`ingest -> parse -> detect -> transform (dbt) -> alerts -> digest`. Every stage is
incremental and idempotent: re-running a day does no duplicate work.

## Results
Full run on 2026-12-24: 30 companies (15 tech, 15 banks), five 10-Ks each, without the LLM
step. The percentages come from [eval/results/results.md](eval/results/results.md), written by
`python eval/run_eval.py`; the change counts are the totals `secdelta detect` prints.

| Measure | Result |
|---|---|
| Risk Factors section extracted | 149 of 150 filings (99.3%) |
| Section boundaries match the filing's own table-of-contents links | 105 of 106 filings that have links (99.1%) |
| Change type correct, controlled-edit benchmark | **93.9%** (macro F1 0.94); cosine similarity alone: 75.1% |
| Stored financials equal the number printed in the filing | 901 of 939 (96.0%) |
| Risk factors compared, 118 year-over-year pairs | 4,138: 1,371 unchanged, 2,348 modified, 205 added, 214 removed |
| Units that never need the LLM (unchanged) | 33.1% |
| Parsing speed, 4 processes | 150 filings in 73 seconds |

**How these were checked.** The benchmark takes real risk factors, makes known edits (a number
changed, "not" added, a sentence added or deleted, half rewritten, risks removed, risks from a
competitor added) and scores the detector on 15 companies that were not used to tune the
threshold. Artificial edits are not the same as real year-over-year changes, so this is not the
accuracy on real pairs. Method and limits:
[decision 0008](docs/decisions/0008-evaluation-without-hand-labels.md).

**Not measured yet:** accuracy on hand-labeled real pairs, and the quality and cost of the LLM
labels (needs an API key).

Fewer units were unchanged than the design assumed. Most risk factors get at least a small edit
each year, so the filter saves less than planned, and the share of text changed says more than a
count of modified risks.

| Daily feed | Leaderboard |
|---|---|
| ![Daily feed](docs/images/feed.png) | ![Leaderboard](docs/images/leaderboard.png) |

Once the LLM step has run, the feed also ranks by materiality and a Sector page shows which risk
categories are rising.

## Quick start
Needs Python 3.11+. The SEC asks every client to identify itself, so put your name and email
in `.env` before the first download. No other key is needed unless you want LLM labels.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[all]"
copy .env.example .env               # put your name + email in SEC_USER_AGENT
.venv\Scripts\secdelta ingest --tickers AAPL,JPM
.venv\Scripts\secdelta parse
.venv\Scripts\secdelta detect            # adds LLM labels if ANTHROPIC_API_KEY is set
.venv\Scripts\secdelta transform
.venv\Scripts\secdelta alerts
.venv\Scripts\secdelta digest --days 365
.venv\Scripts\streamlit run dashboard/app.py
```

Other entry points:
- Tests and lint: `pip install -e ".[dev]"`, then `pytest` and
  `ruff check src tests eval dashboard orchestration`
- Evaluation: `python eval/run_eval.py` (optional hand labels: `streamlit run eval/label_app.py`)
- Daily run: `secdelta run-daily`, or on a schedule with
  `dagster dev -f orchestration/definitions.py`
- Docker: `docker compose up dagster dashboard`

## Layout
```
config/            settings.yaml (thresholds), companies.csv, xbrl_tag_map.csv,
                   event_rules.yaml, alert_rules.yaml
src/secdelta/
  ingest/          EDGAR client, rate limiter, discovery, bronze downloads
  parse/           html -> blocks, section extraction, risk units, XBRL normalization
  detect/          embeddings, alignment, scoring, LLM classifier, events, alerts, digest
  llm/             provider wrapper, versioned prompts, schema, cache
  storage/         bronze store, DuckDB warehouse, silver schema
  evaluation/      metrics, labels, eval runner
  stages.py        one function per pipeline stage (CLI and Dagster share them)
dbt/               staging -> intermediate -> marts (dim_company, dim_filing, fact_*)
orchestration/     Dagster assets + daily schedule
dashboard/         Streamlit app (feed, company, leaderboard, sector)
eval/              run_eval.py, label_app.py, labels/, results/
tests/             offline tests on synthetic filings (no network)
data/              gitignored: bronze/, warehouse.duckdb, digests/
```

## Known limitations
- Windows: clone into a short folder path. Bronze file names are long, and paths over 260
  characters fail.
- Section extraction was tuned on the same 150 filings it is measured on. Expect a lower
  success rate on companies it has not seen.
- The LLM step is covered by offline tests with canned replies. It has not been run on real
  filings yet, so there are no materiality labels, and the dashboard hides the views that need
  them.
- A risk split into two shows up as modified + added (no many-to-one matching yet).
- `total_debt` uses long-term debt tags only; banks have no gross profit or inventory.
- 8-K item 5.02 covers both departures and appointments and is rated high either way, so an
  alert that includes it (such as `liquidity_stress`) is a prompt to look, not a finding.

## Author
Meet Kothari, MS Management Information Systems, Texas A&M University

## License
[MIT](LICENSE). Filing data comes from [SEC EDGAR](https://www.sec.gov/edgar). This is not
investment advice.
