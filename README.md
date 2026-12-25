# SEC Filing Change Detection

A daily pipeline that ingests SEC EDGAR filings, detects **what changed** versus each
company's prior filing (risk-factor text, XBRL financials, 8-K events), classifies how
material each change is, and serves a ranked feed of changes through a DuckDB/dbt
warehouse, a Streamlit dashboard and a watchlist digest.

Full spec: [docs/PROJECT_SPEC.md](docs/PROJECT_SPEC.md) · Design decisions: [docs/decisions/](docs/decisions/)

## Architecture

```mermaid
flowchart LR
  SEC[(SEC EDGAR)] -->|User-Agent, 8 req/s, retries| B[Bronze<br/>raw HTML/JSON<br/>write-once]
  B --> P[Parse<br/>Item 1A, risk units,<br/>XBRL facts, 8-K items]
  P --> S[(Silver<br/>DuckDB)]
  S --> D[Detect<br/>embedding alignment,<br/>section scores]
  D -->|only changed units| L[LLM labels<br/>Pydantic + verbatim<br/>evidence + cache]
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

**Not measured yet.** All numbers come only from `eval/run_eval.py`, which needs a live
ingest and hand-labeled filing pairs in `eval/labels/`. The pipeline has run end to end
(without the LLM step) on real 10-Ks for two companies, AAPL and JPM; accuracy has not
been measured.

## Quick start
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[all]"
copy .env.example .env               # put your name + email in SEC_USER_AGENT
.venv\Scripts\secdelta ingest --tickers AAPL,JPM
.venv\Scripts\secdelta parse
.venv\Scripts\secdelta detect --no-llm   # or without --no-llm once ANTHROPIC_API_KEY is set
.venv\Scripts\secdelta transform
.venv\Scripts\secdelta alerts
.venv\Scripts\secdelta digest --days 365
.venv\Scripts\streamlit run dashboard/app.py
```

Other entry points:
- Tests and lint: `pytest`, `ruff check src tests eval dashboard orchestration`
- Evaluation: `python eval/run_eval.py` (label pairs first: `streamlit run eval/label_app.py`)
- Orchestration: `dagster dev -f orchestration/definitions.py`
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
dashboard/         Streamlit app (feed, company, sector, leaderboard)
eval/              run_eval.py, label_app.py, labels/, results/
tests/             offline tests on synthetic filings (no network)
data/              gitignored: bronze/, warehouse.duckdb, digests/
```

## Known limitations
- Windows: clone into a short folder path. Bronze file names are long, and paths over 260
  characters fail.
- Section extraction and unit splitting are tested on synthetic HTML that mimics real
  filing structure; their success rate on real filings is measured by `secdelta parse`
  once data is ingested.
- A risk split into two shows up as modified + added (no many-to-one matching yet).
- `total_debt` uses long-term debt tags only; banks have no gross profit or inventory.
- 8-K item 5.02 covers both departures and appointments and is rated high either way.
