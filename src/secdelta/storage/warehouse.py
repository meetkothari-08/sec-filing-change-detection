"""DuckDB bookkeeping tables for ingestion.

- `bronze_manifest`: one row per bronze file we tried to fetch. Records where it came
  from, its hash and size, and the HTTP outcome. Failures are rows too, so nothing
  fails silently. Keyed by the bronze path, so re-running a day upserts rather than
  duplicates.
- `filing_index`: one row per discovered in-scope filing (10-K, 10-K/A). This is the
  list Week 2's parser works from. Keyed by accession number.

SQL is kept plain so it ports to Postgres/Snowflake later.
"""

from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import duckdb
from pydantic import BaseModel

from secdelta.storage.silver import ensure_schema

BronzeKind = Literal["ticker_map", "submissions", "companyfacts", "filing_doc", "exhibit13"]
FetchStatus = Literal["downloaded", "not_found", "failed"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bronze_manifest (
    path          VARCHAR PRIMARY KEY,
    url           VARCHAR NOT NULL,
    kind          VARCHAR NOT NULL,
    cik           VARCHAR,
    accession     VARCHAR,
    status        VARCHAR NOT NULL,
    http_status   INTEGER,
    sha256        VARCHAR,
    n_bytes       BIGINT,
    error         VARCHAR,
    fetched_at    TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS filing_index (
    accession       VARCHAR PRIMARY KEY,
    cik             VARCHAR NOT NULL,
    ticker          VARCHAR,
    form            VARCHAR NOT NULL,
    is_amendment    BOOLEAN NOT NULL,
    filing_date     DATE NOT NULL,
    report_date     DATE,
    primary_doc     VARCHAR,
    discovered_at   TIMESTAMP NOT NULL
);
"""


class ManifestRow(BaseModel):
    path: str
    url: str
    kind: BronzeKind
    cik: str | None = None
    accession: str | None = None
    status: FetchStatus
    http_status: int | None = None
    sha256: str | None = None
    n_bytes: int | None = None
    error: str | None = None
    fetched_at: datetime


class FilingIndexRow(BaseModel):
    accession: str
    cik: str
    ticker: str | None
    form: str
    is_amendment: bool
    filing_date: date
    report_date: date | None
    primary_doc: str | None
    discovered_at: datetime


class Warehouse:
    def __init__(self, db_path: Path | str) -> None:
        if isinstance(db_path, Path):
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(db_path))
        self.con.execute(_SCHEMA)
        ensure_schema(self.con)

    def has_document(self, accession: str, kind: BronzeKind) -> bool:
        row = self.con.execute(
            "SELECT 1 FROM bronze_manifest "
            "WHERE accession = ? AND kind = ? AND status = 'downloaded'",
            [accession, kind],
        ).fetchone()
        return row is not None

    def record_fetch(self, row: ManifestRow) -> None:
        self.con.execute(
            """
            INSERT OR REPLACE INTO bronze_manifest
            (path, url, kind, cik, accession, status, http_status, sha256, n_bytes,
             error, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                row.path,
                row.url,
                row.kind,
                row.cik,
                row.accession,
                row.status,
                row.http_status,
                row.sha256,
                row.n_bytes,
                row.error,
                row.fetched_at,
            ],
        )

    def upsert_filings(self, rows: Iterable[FilingIndexRow]) -> int:
        """Insert newly discovered filings; existing accessions keep their first discovered_at."""
        count = 0
        for r in rows:
            self.con.execute(
                """
                INSERT INTO filing_index
                (accession, cik, ticker, form, is_amendment, filing_date, report_date,
                 primary_doc, discovered_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (accession) DO NOTHING
                """,
                [
                    r.accession,
                    r.cik,
                    r.ticker,
                    r.form,
                    r.is_amendment,
                    r.filing_date,
                    r.report_date,
                    r.primary_doc,
                    r.discovered_at,
                ],
            )
            count += 1
        return count

    def manifest_counts(self) -> list[tuple[str, str, int]]:
        return self.con.execute(
            "SELECT kind, status, COUNT(*) FROM bronze_manifest GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()

    def filing_counts(self) -> list[tuple[str, str, int]]:
        return self.con.execute(
            "SELECT ticker, form, COUNT(*) FROM filing_index GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()

    def close(self) -> None:
        self.con.close()
