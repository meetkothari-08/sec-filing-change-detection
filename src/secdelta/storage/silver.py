"""Silver and detection tables in DuckDB, plus small writer helpers.

Naming: `silver_*` tables hold cleaned, structured data written by Python. The dbt
project reads them as sources and builds the gold star schema (`dim_*`, `fact_*`).

Every writer is idempotent: it deletes the rows for the key it is about to write, then
inserts, inside one transaction. Re-running a stage therefore replaces rather than
duplicates.
"""

import json
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

import duckdb

SILVER_SCHEMA = """
CREATE TABLE IF NOT EXISTS silver_companies (
    ticker VARCHAR PRIMARY KEY,
    cik VARCHAR,
    name VARCHAR NOT NULL,
    sector VARCHAR NOT NULL,
    industry VARCHAR
);

CREATE TABLE IF NOT EXISTS ref_event_rules (
    item_code VARCHAR PRIMARY KEY,
    event_type VARCHAR NOT NULL,
    severity VARCHAR NOT NULL,
    description VARCHAR
);

CREATE TABLE IF NOT EXISTS silver_sections (
    accession VARCHAR NOT NULL,
    section VARCHAR NOT NULL,
    parser_version VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    method VARCHAR NOT NULL,
    confidence DOUBLE NOT NULL,
    n_chars INTEGER NOT NULL,
    n_units INTEGER NOT NULL,
    split_method VARCHAR,
    section_text VARCHAR,
    warnings VARCHAR,
    parsed_at TIMESTAMP NOT NULL,
    PRIMARY KEY (accession, section)
);

CREATE TABLE IF NOT EXISTS silver_risk_units (
    accession VARCHAR NOT NULL,
    section VARCHAR NOT NULL,
    unit_index INTEGER NOT NULL,
    heading VARCHAR,
    group_heading VARCHAR,
    body VARCHAR,
    unit_text VARCHAR NOT NULL,
    text_hash VARCHAR NOT NULL,
    n_chars INTEGER NOT NULL,
    split_method VARCHAR NOT NULL,
    PRIMARY KEY (accession, section, unit_index)
);

CREATE TABLE IF NOT EXISTS silver_xbrl_facts (
    cik VARCHAR NOT NULL,
    metric VARCHAR NOT NULL,
    fiscal_year INTEGER NOT NULL,
    period_start DATE,
    period_end DATE NOT NULL,
    value DOUBLE NOT NULL,
    unit VARCHAR NOT NULL,
    tag VARCHAR NOT NULL,
    accession VARCHAR NOT NULL,
    form VARCHAR NOT NULL,
    filed DATE NOT NULL,
    n_candidates INTEGER NOT NULL,
    restated BOOLEAN NOT NULL,
    PRIMARY KEY (cik, metric, period_end)
);

CREATE TABLE IF NOT EXISTS silver_events (
    accession VARCHAR NOT NULL,
    cik VARCHAR NOT NULL,
    filing_date DATE NOT NULL,
    item_code VARCHAR NOT NULL,
    PRIMARY KEY (accession, item_code)
);

CREATE TABLE IF NOT EXISTS silver_unit_changes (
    accession VARCHAR NOT NULL,
    prior_accession VARCHAR NOT NULL,
    section VARCHAR NOT NULL,
    change_id VARCHAR NOT NULL,
    change_type VARCHAR NOT NULL,
    current_index INTEGER,
    prior_index INTEGER,
    similarity DOUBLE,
    fuzzy_ratio DOUBLE,
    current_text VARCHAR,
    prior_text VARCHAR,
    alignment_version VARCHAR NOT NULL,
    PRIMARY KEY (change_id)
);

CREATE TABLE IF NOT EXISTS silver_section_scores (
    accession VARCHAR NOT NULL,
    prior_accession VARCHAR NOT NULL,
    section VARCHAR NOT NULL,
    similarity DOUBLE NOT NULL,
    pct_changed DOUBLE NOT NULL,
    n_unchanged INTEGER NOT NULL,
    n_modified INTEGER NOT NULL,
    n_added INTEGER NOT NULL,
    n_removed INTEGER NOT NULL,
    alignment_version VARCHAR NOT NULL,
    PRIMARY KEY (accession, section)
);

CREATE TABLE IF NOT EXISTS silver_change_labels (
    change_id VARCHAR PRIMARY KEY,
    accession VARCHAR NOT NULL,
    change_type VARCHAR NOT NULL,
    category VARCHAR NOT NULL,
    materiality VARCHAR NOT NULL,
    summary VARCHAR NOT NULL,
    evidence_old VARCHAR,
    evidence_new VARCHAR,
    evidence_verified BOOLEAN NOT NULL,
    prompt_version VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    from_cache BOOLEAN NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    labeled_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key VARCHAR PRIMARY KEY,
    prompt_version VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    response_json VARCHAR NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    created_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id VARCHAR NOT NULL,
    stage VARCHAR NOT NULL,
    started_at TIMESTAMP NOT NULL,
    finished_at TIMESTAMP NOT NULL,
    n_items INTEGER NOT NULL,
    details VARCHAR,
    PRIMARY KEY (run_id, stage)
);

CREATE TABLE IF NOT EXISTS fact_alerts (
    alert_id VARCHAR PRIMARY KEY,
    cik VARCHAR NOT NULL,
    ticker VARCHAR,
    alert_type VARCHAR NOT NULL,
    severity VARCHAR NOT NULL,
    signals VARCHAR NOT NULL,
    anchor_date DATE NOT NULL,
    created_at TIMESTAMP NOT NULL
);
"""


def ensure_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(SILVER_SCHEMA)


def replace_rows(
    con: duckdb.DuckDBPyConnection,
    table: str,
    key: dict[str, Any] | None,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
) -> int:
    """Delete rows matching `key` (all rows if key is None), then insert `rows`, atomically."""
    where = " AND ".join(f"{col} = ?" for col in (key or {}))
    placeholders = ", ".join("?" for _ in columns)
    con.execute("BEGIN TRANSACTION")
    try:
        if key is None:
            con.execute(f"DELETE FROM {table}")
        elif key:
            con.execute(f"DELETE FROM {table} WHERE {where}", list(key.values()))
        if rows:
            con.executemany(
                f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
                [list(r) for r in rows],
            )
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return len(rows)


def record_run(
    con: duckdb.DuckDBPyConnection,
    stage: str,
    started_at: datetime,
    finished_at: datetime,
    n_items: int,
    details: dict[str, Any],
) -> str:
    """Log one pipeline stage run. Throughput metrics in eval come from this table."""
    run_id = str(uuid.uuid4())
    con.execute(
        "INSERT INTO pipeline_runs (run_id, stage, started_at, finished_at, n_items, details) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [run_id, stage, started_at, finished_at, n_items, json.dumps(details, default=str)],
    )
    return run_id
