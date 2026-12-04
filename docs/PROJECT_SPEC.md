# SEC Filing Change Detection System — Project Spec

## 1. Summary

A data pipeline that ingests SEC filings daily, detects **what changed** versus each company's previous filing (in narrative text, in reported financials, and through 8-K events), classifies how material each change is, and serves a ranked feed of changes through a warehouse, dashboard and alerts.

**Pitch:** "A pipeline that ingests SEC filings daily, detects what changed versus each company's prior filing in both text and financials, and gives analysts a ranked feed of material changes instead of 300-page documents."

**Purpose:** portfolio project for Summer 2027 data internships (Data Analyst/BA, Data Engineer, AI/ML). It must look and behave like an industry system: real data, layered architecture, tests, orchestration, and a measured evaluation.

**Explicitly out of scope:** any chatbot, "chat with a filing", or RAG Q&A feature. The owner already has a RAG project, and this one must show different skills (longitudinal change detection, structured financial data modeling, event detection, analytics engineering).

## 2. Users and questions answered

| User | Question |
|---|---|
| Equity research analyst | What new risks did a company add this year? |
| Credit / risk analyst | Which portfolio companies added going-concern, liquidity or covenant language? |
| Auditor / compliance | Who disclosed a material weakness or changed accounting policies? |
| Portfolio manager | Which companies rewrote their 10-K the most this year? (see "Lazy Prices", Cohen, Malloy & Nguyen, Journal of Finance 2020) |

## 3. Data sources (all SEC EDGAR, free)

- **Submissions API**: `https://data.sec.gov/submissions/CIK##########.json` (10-digit zero-padded CIK). Lists a company's filings, form types, dates, accession numbers and primary documents. Used to discover new filings.
- **Filing documents**: primary HTML documents under `https://www.sec.gov/Archives/edgar/data/{cik}/{accession_no_dashes}/{primary_doc}`.
- **XBRL company facts**: `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`. Structured financial facts (us-gaap taxonomy).
- **Ticker ↔ CIK map**: `https://www.sec.gov/files/company_tickers.json`.
- **8-K item codes** (from filing metadata / document), e.g. 1.01 material agreement, 2.02 results of operations, 5.02 officer/director departure or appointment, 4.02 non-reliance on prior financials.

**Mandatory access rules (SEC fair-access policy):**
- Every request sends a descriptive `User-Agent` header with name and email, read from config (`SEC_USER_AGENT`), e.g. `"Meet Kothari meet@example.com"`.
- Stay under 10 requests/second globally (target ≤ 8). Use a shared rate limiter, retries with exponential backoff on 429/5xx, and caching so nothing is downloaded twice.

**Key 10-K sections:**
- Item 1A Risk Factors (primary target for text change detection)
- Item 3 Legal Proceedings
- Item 7 MD&A
- Item 9A Controls and Procedures (material weakness)

(10-Q equivalent of risk factors: Part II, Item 1A.)

## 4. Architecture

Medallion layers, orchestrated daily.

```
SEC EDGAR → 1. INGEST → 2. PARSE → 3. DETECT CHANGES → 4. SERVE
            Bronze      Silver     Gold                  Dashboard, alerts
```

- **Bronze**: raw downloads exactly as received (HTML, JSON), immutable, partitioned by `cik/accession`. Enables reprocessing.
- **Silver**: cleaned, structured data — filings, extracted sections, risk units (heading + body), normalized XBRL facts, 8-K events.
- **Gold**: business outputs — section change scores, unit-level changes with LLM labels, financial deltas and anomaly flags, event severity, combined alerts.

Pipeline must be **incremental and idempotent**: re-running a day does not duplicate data; only new or changed filings are processed.

## 5. Change detection engines

### Engine A — Text change detection (core feature)

1. **Section extraction**: pull Item 1A (and later 3, 7, 9A) from current and prior 10-K. HTML varies a lot between companies — use robust heuristics (table-of-contents skipping, item-heading regexes, fallbacks) and record extraction confidence. Log failures; never silently return empty sections.
2. **Unit splitting**: split Risk Factors into units = risk heading + its paragraphs. Fallback to paragraph-level when headings are not detectable.
3. **Alignment**: embed units (sentence-transformers, local) and match current units to prior units with cosine similarity plus a fuzzy-text check. Handle reordering; consider splits/merges (one-to-many) as a later improvement.

   | Outcome | Rule (initial thresholds, tune on labeled data) |
   |---|---|
   | Unchanged | similarity > 0.97 |
   | Modified | 0.75 – 0.97 |
   | Added | current unit with no prior match ≥ 0.75 |
   | Removed | prior unit with no current match ≥ 0.75 |

   Thresholds live in config, not code.
4. **LLM classification, only for non-unchanged units** (cost control — most units are unchanged and never reach the LLM). Structured JSON output validated with Pydantic:
   ```json
   {
     "change_type": "added | removed | modified",
     "category": "one of the fixed taxonomy",
     "summary": "one sentence describing what changed",
     "materiality": "high | medium | low",
     "evidence_old": "quoted text from prior filing or null",
     "evidence_new": "quoted text from current filing or null"
   }
   ```
   Fixed category taxonomy: cybersecurity, ai_technology, supply_chain, regulatory, litigation, macro_rates, geopolitical, climate_esg, liquidity_debt, competition, customer_concentration, accounting_controls, labor, other.
   Evidence must be verbatim substrings of the source text (verify programmatically; flag mismatches). Cache LLM responses keyed by hash of inputs + prompt version.
5. **Section change score**: per filing and section, compute overall similarity / percent changed (Lazy Prices style) for ranking.

### Engine B — Financial change detection

1. Pull XBRL company facts.
2. **Tag normalization layer**: map variant us-gaap tags to canonical metrics (e.g. revenue ← `Revenues`, `RevenueFromContractWithCustomerExcludingAssessedTax`, `SalesRevenueNet`). Keep the mapping as a seed/config table, with priority order.
3. Handle duplicates and restatements (prefer latest filed value for a period; keep fiscal period and form).
4. Compute YoY and QoQ changes and ratios: gross/operating/net margin, debt-to-equity, current ratio, days sales outstanding, inventory vs revenue growth.
5. Anomaly flags: unusual vs the company's own history and vs sector peers (e.g. |z| > 2). Thresholds in config.

Canonical metrics (initial): revenue, gross_profit, operating_income, net_income, cash_and_equivalents, total_debt, total_assets, total_liabilities, stockholders_equity, inventory, accounts_receivable, rnd_expense, operating_cash_flow, capex.

### Engine C — 8-K event feed (stretch)

Map 8-K item codes to event types and severity (e.g. 5.02 CEO/CFO departure = high, 4.02 non-reliance = high, 2.02 earnings = normal).

### Combined alerts

High-priority alert when signals coincide for a company within a window, e.g. new liquidity risk factor + cash down > 40% YoY + CFO departure. Alert rules defined in config.

## 6. Gold data model (star schema)

| Table | Grain / contents |
|---|---|
| `dim_company` | cik, ticker, name, sector, industry |
| `dim_filing` | accession, cik, form_type, period_of_report, filed_at, prior_accession |
| `fact_section_change` | accession, section, similarity, pct_changed, n_added, n_removed, n_modified |
| `fact_text_change` | one row per changed unit: accession, section, change_type, category, materiality, summary, evidence_old, evidence_new, similarity, prompt_version |
| `fact_financials` | cik, fiscal_period, metric, value, yoy_pct, qoq_pct, anomaly_flag |
| `fact_events` | accession, item_code, event_type, severity, filed_at |
| `fact_alerts` | cik, alert_type, severity, signals, created_at |

## 7. Serving

**Dashboard (Streamlit first; optional Power BI/Tableau version later):**
1. Daily feed — new filings ranked by materiality of changes
2. Company view — side-by-side risk factor diff with highlights + financial trend charts
3. Sector view — rising risk categories across a sector year over year
4. Leaderboard — companies with the largest 10-K rewrites

**Alerts:** daily digest (email or Slack webhook) of high-materiality changes for a watchlist.

## 8. Evaluation (required — this is what makes the project credible)

- **Labeled set**: ~100 filing pairs hand-labeled at unit level (unchanged / modified / added / removed) plus materiality labels on a subset. Stored in `eval/labels/`. A small labeling helper script/UI is welcome.
- **Metrics**:
  - Alignment / change-type accuracy and per-class precision, recall, F1
  - Materiality agreement with labels
  - Section extraction success rate
  - Financial extraction accuracy (spot checks vs reported statements)
  - Cost: LLM $ per filing, % of units filtered before the LLM
  - Throughput: filings per hour, filing-to-alert latency
- **Ablations**: embeddings-only vs embeddings + LLM; threshold sweeps.
- Results written to `eval/results/` as a markdown table + JSON, reproducible with one command.
- **Never invent or estimate metrics.** Resume numbers come only from these measured results.

## 9. Tech stack

| Layer | Tools |
|---|---|
| Language | Python 3.11+ |
| Ingestion | httpx (or requests), tenacity for retries, custom rate limiter |
| Parsing | BeautifulSoup / lxml; may evaluate `edgartools` or `sec-parsers` as helpers but own the core logic |
| Storage | DuckDB + Parquet (local); keep SQL portable to Postgres/Snowflake |
| Transform | dbt (dbt-duckdb) for silver → gold models and tests |
| Embeddings | sentence-transformers (local) |
| LLM | provider-agnostic wrapper with structured JSON output |
| Validation | Pydantic |
| Orchestration | Dagster (preferred) or Airflow |
| Dashboard | Streamlit |
| Quality | pytest, ruff, pre-commit, GitHub Actions CI |
| Packaging | uv or pip + pyproject.toml, Docker Compose |

## 10. Proposed repo structure

```
sec-change-detection/
├── CLAUDE.md
├── README.md                # architecture diagram, results table, demo GIF
├── pyproject.toml
├── .env.example             # SEC_USER_AGENT, LLM_API_KEY, ...
├── config/
│   ├── settings.yaml        # thresholds, universe, rate limits
│   ├── companies.csv        # MVP universe (tickers, sectors)
│   └── xbrl_tag_map.csv
├── src/secdelta/
│   ├── ingest/              # edgar client, rate limiter, downloaders
│   ├── parse/               # section extraction, unit splitting, xbrl normalize
│   ├── detect/              # alignment, llm classifier, financial deltas, events, alerts
│   ├── llm/                 # provider wrapper, prompts (versioned), cache
│   ├── storage/             # duckdb helpers, bronze/silver writers
│   └── cli.py
├── dbt/                     # dbt project (silver → gold)
├── orchestration/           # dagster assets / schedules
├── dashboard/               # streamlit app
├── eval/
│   ├── labels/
│   ├── results/
│   └── run_eval.py
├── data/                    # gitignored: bronze/, silver/, warehouse.duckdb
├── tests/
└── docker-compose.yml
```

## 11. Scope and build plan

**MVP universe**: ~30 companies in 2 sectors (tech + banks), 10-K only, 3–5 fiscal years.

| Week | Milestone | Done when |
|---|---|---|
| 1 | Repo setup + ingestion | Project scaffold, config, EDGAR client with User-Agent, rate limiter, retries, caching; bronze layer populated for MVP universe; tests for client |
| 2 | Parsing | Item 1A extraction with confidence + failure logging; risk unit splitting; silver tables; extraction success rate measured |
| 3 | Engine A | Embedding alignment, change-type assignment, section change scores; LLM classifier with Pydantic validation, evidence check, caching |
| 4 | Engine B + dbt | XBRL tag normalization, financial deltas, anomaly flags; dbt gold models + tests (star schema) |
| 5 | Evaluation | Labeled set, `run_eval.py`, metrics + ablations, threshold tuning |
| 6 | Serving + orchestration | Streamlit dashboard (4 pages), daily Dagster schedule, alert digest |
| 7+ (stretch) | Scale + Engine C | S&P 500, 10-Qs, 8-K events, combined alerts, sector trends, Docker Compose, CI, README polish, demo video |

## 12. Known hard problems (document decisions in `docs/decisions/`)

1. Messy, inconsistent HTML section extraction
2. XBRL tag inconsistency and restated values
3. Unit alignment with reordering, splits and merges
4. LLM reliability: structured output, verbatim evidence, no invented changes
5. Cost and scale: filter before LLM, caching, incremental processing

Each of these is an interview story; keep short decision records (problem, options, choice, result).
