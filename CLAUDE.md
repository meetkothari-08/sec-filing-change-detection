# CLAUDE.md

## Project

SEC Filing Change Detection System: a daily pipeline that ingests SEC EDGAR filings, detects what changed versus each company's prior filing (risk-factor text, XBRL financials, 8-K events), classifies materiality, and serves results through a DuckDB/dbt warehouse, a Streamlit dashboard and alerts.

Full spec, architecture, data model and week-by-week plan: @docs/PROJECT_SPEC.md

## About the owner and the goal

- Owner: Meet Kothari, MS MIS student at Texas A&M, building this as a portfolio project for Summer 2027 data internships (Data Analyst/BA, Data Engineer, AI/ML).
- He must be able to explain every component in interviews. So:
  - Work milestone by milestone (see the build plan in the spec), not the whole project at once.
  - Before writing a significant component, briefly explain the approach and the trade-off in plain words.
  - After finishing a milestone, summarize what was built, why, and what could be asked about it in an interview.
  - Record notable design decisions as short notes in `docs/decisions/` (problem, options, choice, result).

## Hard rules

- **No chatbot / RAG / "chat with a filing" features.** This project must stay distinct from the owner's RAG project.
- **SEC access:** every request sends `User-Agent` from `SEC_USER_AGENT` in `.env`; stay under 10 requests/second (target ≤ 8) via one shared rate limiter; retry with backoff on 429/5xx; cache downloads so nothing is fetched twice.
- **Bronze data is immutable.** Pipelines are incremental and idempotent.
- **Never fabricate metrics or results.** Evaluation numbers come only from `eval/run_eval.py` output. If something wasn't measured, say so.
- **LLM calls only for units that are not unchanged.** Validate output with Pydantic, verify evidence quotes are verbatim substrings of the source, cache by input hash + prompt version, version prompts.
- Thresholds, universe and alert rules live in `config/`, not hardcoded.
- Secrets only in `.env` (gitignored); keep `.env.example` updated. Never commit data files or the DuckDB database.

## Conventions

- Python 3.11+, package code under `src/secdelta/`, type hints everywhere, Pydantic models for structured records.
- Format and lint with ruff; tests with pytest. Add tests alongside each new module (use saved fixture filings in `tests/fixtures/` so tests never hit the network).
- SQL transformations for silver → gold go in the dbt project with dbt tests (unique, not_null, relationships, accepted_values).
- Logging via the standard `logging` module, structured enough to debug extraction failures; no silent failures (log and record extraction confidence).
- Keep functions small and readable; prefer clarity over cleverness, since the owner will walk interviewers through this code.

## Commands

- Install: `python -m venv .venv` then `.venv\Scripts\python -m pip install -e ".[all]"` (just `.[dev]` for tests; uv also works)
- Ingest MVP universe into bronze: `secdelta ingest` (subset: `secdelta ingest --tickers AAPL,JPM`)
- Parse bronze -> silver: `secdelta parse`
- Detect changes: `secdelta detect` (embeddings only, no API calls: `secdelta detect --no-llm`)
- Run dbt (silver -> gold + tests): `secdelta transform`
- Alerts and digest: `secdelta alerts`, `secdelta digest --days 1` (Slack only with `--send`)
- Whole daily pipeline: `secdelta run-daily`; Dagster: `dagster dev -f orchestration/definitions.py`
- Show bronze/manifest status: `secdelta status`
- Run tests: `pytest`
- Lint/format: `ruff check src tests eval dashboard orchestration` and `ruff format src tests eval dashboard orchestration`
- Run eval: `python eval/run_eval.py` (labeling app: `streamlit run eval/label_app.py`)
- Launch dashboard: `streamlit run dashboard/app.py`

## Current status

All milestones are built and tested. Full live run on 2026-12-24: 30 companies, 5 10-Ks each, embeddings only. The LLM step has not been run yet.

- [x] Week 1: repo setup + ingestion
- [x] Week 2: parsing (Item 1A extraction, risk units, XBRL normalization, 8-K items, silver tables)
- [x] Week 3: Engine A (alignment, section scores, LLM classifier with validation, evidence check, cache)
- [x] Week 4: Engine B + dbt gold star schema with tests
- [x] Week 5: evaluation harness (`eval/run_eval.py`): controlled-edit benchmark and checks against the filings (decision 0008); labeling app built, **no hand labels yet**
- [x] Week 6: alerts, digest, Dagster schedule, Streamlit dashboard
- [x] Stretch (partial): 8-K events, combined alerts, Docker Compose, CI
- [x] First live run on AAPL + JPM (`detect --no-llm`)
- [x] Live run on the full MVP universe (`detect --no-llm`)
- [ ] LLM labels (needs `ANTHROPIC_API_KEY`)
- [ ] Hand-label ~100 filing pairs and financial spot checks, then run the eval
- [ ] Later: S&P 500 scale, 10-Qs, many-to-one unit matching
