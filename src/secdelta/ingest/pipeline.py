"""Bronze ingestion for the company universe. Incremental and idempotent.

For each run date:
  1. Snapshot the ticker -> CIK map (once per day).
  2. Per company:
     a. snapshot the submissions JSON (plus older pages that overlap our window),
     b. pick in-scope filings and record them in `filing_index`,
     c. download each 10-K primary document unless it is already in bronze,
     d. snapshot XBRL company facts, but only if we have none yet or a new 10-K
        arrived in this run (facts only change when the company files).
  3. One company failing never stops the others: it is logged and reported.

Re-running the same day makes no new downloads: every target path already exists.
"""

import csv
import json
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from secdelta.config import AppSettings
from secdelta.ingest.client import EdgarClient, EdgarError, EdgarNotFoundError
from secdelta.ingest.discovery import (
    FilingRecord,
    TickerInfo,
    accession_no_dashes,
    find_annual_report,
    pages_to_fetch,
    parse_filings_block,
    parse_ticker_map,
    select_filings,
    window_start,
)
from secdelta.storage.bronze import BronzeStore, cik10
from secdelta.storage.warehouse import BronzeKind, FilingIndexRow, ManifestRow, Warehouse

logger = logging.getLogger(__name__)

Outcome = Literal["cached", "downloaded", "not_found", "failed"]


class Company(BaseModel):
    ticker: str
    name: str
    sector: str
    industry: str = ""


@dataclass
class IngestSummary:
    outcomes: Counter = field(default_factory=Counter)  # (kind, outcome) -> count
    companies_ok: list[str] = field(default_factory=list)
    companies_failed: dict[str, str] = field(default_factory=dict)  # ticker -> reason


def load_universe(path: Path) -> list[Company]:
    with path.open(newline="", encoding="utf-8") as f:
        return [Company.model_validate(row) for row in csv.DictReader(f)]


class Ingestor:
    def __init__(
        self,
        client: EdgarClient,
        store: BronzeStore,
        warehouse: Warehouse,
        settings: AppSettings,
        run_date: date,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.client = client
        self.store = store
        self.warehouse = warehouse
        self.settings = settings
        self.run_date = run_date
        self.now = now
        self.since = window_start(run_date, settings.ingest.years_back)
        self.summary = IngestSummary()

    # ---- public --------------------------------------------------------------------

    def run(self, companies: list[Company]) -> IngestSummary:
        ticker_map = self._load_ticker_map()
        for company in companies:
            try:
                self._ingest_company(company, ticker_map)
                self.summary.companies_ok.append(company.ticker)
            except Exception as exc:  # isolate failures per company, but never hide them
                logger.exception("company_failed ticker=%s", company.ticker)
                self.summary.companies_failed[company.ticker] = f"{type(exc).__name__}: {exc}"
        return self.summary

    # ---- steps ---------------------------------------------------------------------

    def _load_ticker_map(self) -> dict[str, TickerInfo]:
        url = f"{self.settings.sec.archives_base_url}/files/company_tickers.json"
        path = self.store.ticker_map_path(self.run_date)
        outcome = self._fetch(url, path, "ticker_map")
        if outcome in ("not_found", "failed"):
            raise RuntimeError(f"Could not fetch the ticker map from {url}; see logs.")
        return parse_ticker_map(_read_json(path))

    def _ingest_company(self, company: Company, ticker_map: dict[str, TickerInfo]) -> None:
        info = ticker_map.get(company.ticker.upper())
        if info is None:
            raise LookupError(f"Ticker {company.ticker} not found in SEC ticker map")
        cik = info.cik
        logger.info("company_start ticker=%s cik=%s", company.ticker, cik10(cik))

        records = self._discover_filings(cik)
        forms = self.settings.ingest.forms
        amendments = self.settings.ingest.amendment_forms
        in_scope = select_filings(records, [*forms, *amendments], self.since)
        self.warehouse.upsert_filings(self._index_rows(in_scope, company.ticker, set(amendments)))

        new_docs = 0
        for filing in in_scope:
            if filing.form not in forms:
                continue  # amendments are indexed but not downloaded in the MVP
            if self._download_filing_doc(filing) == "downloaded":
                new_docs += 1
            if company.ticker in self.settings.ingest.exhibit13_tickers:
                self._download_exhibit13(filing)

        self._maybe_fetch_companyfacts(cik, new_docs)
        logger.info(
            "company_done ticker=%s filings_in_scope=%d new_docs=%d",
            company.ticker,
            len(in_scope),
            new_docs,
        )

    def _discover_filings(self, cik: int) -> list[FilingRecord]:
        base = self.settings.sec.data_base_url
        main_page = f"CIK{cik10(cik)}.json"
        main_path = self.store.submissions_path(cik, self.run_date, main_page)
        if self._fetch(f"{base}/submissions/{main_page}", main_path, "submissions", cik) in (
            "not_found",
            "failed",
        ):
            raise RuntimeError(f"Could not fetch submissions for CIK {cik10(cik)}")

        submissions = _read_json(main_path)
        records = parse_filings_block(submissions["filings"]["recent"], cik)

        for page in pages_to_fetch(submissions, self.since):
            page_path = self.store.submissions_path(cik, self.run_date, page)
            outcome = self._fetch(f"{base}/submissions/{page}", page_path, "submissions", cik)
            if outcome in ("not_found", "failed"):
                raise RuntimeError(f"Could not fetch submissions page {page}")
            records.extend(parse_filings_block(_read_json(page_path), cik))
        return records

    def _download_filing_doc(self, filing: FilingRecord) -> Outcome:
        if not filing.primary_doc:
            logger.warning("no_primary_doc accession=%s", filing.accession)
            return "failed"
        url = (
            f"{self.settings.sec.archives_base_url}/Archives/edgar/data/"
            f"{filing.cik}/{accession_no_dashes(filing.accession)}/{filing.primary_doc}"
        )
        path = self.store.filing_doc_path(filing.cik, filing.accession, filing.primary_doc)
        return self._fetch(url, path, "filing_doc", filing.cik, filing.accession)

    def _download_exhibit13(self, filing: FilingRecord) -> None:
        """Fetch the annual report that some banks file next to a short 10-K wrapper."""
        if self.warehouse.has_document(filing.accession, "exhibit13"):
            self.summary.outcomes[("exhibit13", "cached")] += 1
            return
        folder = (
            f"{self.settings.sec.archives_base_url}/Archives/edgar/data/"
            f"{filing.cik}/{accession_no_dashes(filing.accession)}"
        )
        try:
            items = self.client.get(f"{folder}/index.json").json()["directory"]["item"]
        except EdgarError as exc:
            logger.error("exhibit_index_failed accession=%s error=%s", filing.accession, exc)
            self.summary.outcomes[("exhibit13", "failed")] += 1
            return
        name = find_annual_report(items, filing.primary_doc)
        if name is None:
            logger.warning("no_annual_report_exhibit accession=%s", filing.accession)
            return
        path = self.store.filing_doc_path(filing.cik, filing.accession, name)
        self._fetch(f"{folder}/{name}", path, "exhibit13", filing.cik, filing.accession)

    def _maybe_fetch_companyfacts(self, cik: int, new_docs: int) -> None:
        if new_docs == 0 and self.store.latest_companyfacts(cik) is not None:
            return
        url = f"{self.settings.sec.data_base_url}/api/xbrl/companyfacts/CIK{cik10(cik)}.json"
        self._fetch(url, self.store.companyfacts_path(cik, self.run_date), "companyfacts", cik)

    # ---- the one place that downloads ---------------------------------------------

    def _fetch(
        self,
        url: str,
        path: Path,
        kind: BronzeKind,
        cik: int | None = None,
        accession: str | None = None,
    ) -> Outcome:
        """Download `url` into bronze at `path` unless it is already there; record the result."""
        if path.exists():
            self.summary.outcomes[(kind, "cached")] += 1
            return "cached"

        base = {
            "path": path.as_posix(),
            "url": url,
            "kind": kind,
            "cik": cik10(cik) if cik is not None else None,
            "accession": accession,
            "fetched_at": self.now(),
        }
        outcome: Outcome
        try:
            response = self.client.get(url)
        except EdgarNotFoundError as exc:
            logger.warning("not_found kind=%s url=%s", kind, url)
            row = ManifestRow(**base, status="not_found", http_status=404, error=str(exc))
            outcome = "not_found"
        except EdgarError as exc:
            logger.error("fetch_failed kind=%s url=%s error=%s", kind, url, exc)
            row = ManifestRow(**base, status="failed", http_status=exc.status_code, error=str(exc))
            outcome = "failed"
        else:
            result = self.store.write_once(path, response.content)
            row = ManifestRow(
                **base,
                status="downloaded",
                http_status=response.status_code,
                sha256=result.sha256,
                n_bytes=result.n_bytes,
            )
            outcome = "downloaded"

        self.warehouse.record_fetch(row)
        self.summary.outcomes[(kind, outcome)] += 1
        return outcome

    def _index_rows(
        self, filings: list[FilingRecord], ticker: str, amendment_forms: set[str]
    ) -> list[FilingIndexRow]:
        now = self.now()
        return [
            FilingIndexRow(
                accession=f.accession,
                cik=cik10(f.cik),
                ticker=ticker,
                form=f.form,
                is_amendment=f.form in amendment_forms,
                filing_date=f.filing_date,
                report_date=f.report_date,
                primary_doc=f.primary_doc,
                discovered_at=now,
            )
            for f in filings
        ]


def _read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)
