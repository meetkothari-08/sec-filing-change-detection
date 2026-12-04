# SEC Filing Change Detection

A daily pipeline that ingests SEC EDGAR filings, detects **what changed** versus each
company's prior filing (risk-factor text, XBRL financials, 8-K events), classifies how
material each change is, and serves a ranked feed of changes.

Full spec: [docs/PROJECT_SPEC.md](docs/PROJECT_SPEC.md) · Design decisions: [docs/decisions/](docs/decisions/)

## Status
- **Week 1: ingestion (bronze layer).** EDGAR client with User-Agent, shared 8 req/s
  token-bucket limiter, retries with backoff, write-once bronze storage, DuckDB manifest.

## Quick start
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
copy .env.example .env          # then put your name + email in SEC_USER_AGENT
.venv\Scripts\secdelta ingest --tickers AAPL,JPM
.venv\Scripts\secdelta status
.venv\Scripts\python -m pytest
```

## Layout
```
config/            settings.yaml (limits, window), companies.csv (MVP universe)
src/secdelta/
  ingest/          rate_limiter.py, client.py, discovery.py, pipeline.py
  storage/         bronze.py (write-once raw files), warehouse.py (DuckDB manifest)
  cli.py           `secdelta ingest`, `secdelta status`
tests/             offline tests; fixtures are SEC-shaped synthetic JSON
data/              gitignored: bronze/, warehouse.duckdb
```
