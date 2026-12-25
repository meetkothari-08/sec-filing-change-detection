"""Turn SEC JSON into the list of filings we want. Pure functions, no network.

Submissions API shape (https://data.sec.gov/submissions/CIK##########.json):

    {"cik": "320193", "name": "...",
     "filings": {
        "recent": {"accessionNumber": [...], "form": [...], "filingDate": [...],
                   "reportDate": [...], "primaryDocument": [...], ...},   # column arrays
        "files":  [{"name": "CIK0000320193-submissions-001.json",
                    "filingFrom": "1994-01-26", "filingTo": "2015-03-02", ...}]}}

Gotcha: `recent` only holds about the latest 1,000 filings. Large banks file thousands
of prospectus supplements (424B2), so their older 10-Ks are only in the extra pages
listed under `files`. `pages_to_fetch` picks the pages that overlap our date window;
each page has the same column layout as `recent`.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

from pydantic import BaseModel


class TickerInfo(BaseModel):
    ticker: str
    cik: int
    title: str


class FilingRecord(BaseModel):
    cik: int
    accession: str
    form: str
    filing_date: date
    report_date: date | None
    primary_doc: str | None
    items: list[str] = []  # 8-K item codes, e.g. ["2.02", "9.01"]


def parse_ticker_map(payload: dict[str, Any]) -> dict[str, TickerInfo]:
    """company_tickers.json is {"0": {"cik_str": 320193, "ticker": "AAPL", "title": ...}, ...}."""
    out: dict[str, TickerInfo] = {}
    for entry in payload.values():
        ticker = str(entry["ticker"]).upper()
        # The file can list a ticker more than once; keep the first occurrence.
        out.setdefault(
            ticker, TickerInfo(ticker=ticker, cik=int(entry["cik_str"]), title=entry["title"])
        )
    return out


def parse_filings_block(block: dict[str, Sequence[Any]], cik: int) -> list[FilingRecord]:
    """Convert one column-oriented block (`recent` or an extra page) into records."""
    accessions = block.get("accessionNumber", [])
    n = len(accessions)
    forms = block.get("form", [""] * n)
    filing_dates = block.get("filingDate", [""] * n)
    report_dates = block.get("reportDate", [""] * n)
    primary_docs = block.get("primaryDocument", [""] * n)
    items = block.get("items", [""] * n)

    records = []
    for i in range(n):
        records.append(
            FilingRecord(
                cik=cik,
                accession=accessions[i],
                form=forms[i],
                filing_date=date.fromisoformat(filing_dates[i]),
                report_date=_optional_date(report_dates[i]),
                primary_doc=primary_docs[i] or None,
                items=_split_items(items[i]),
            )
        )
    return records


def pages_to_fetch(submissions: dict[str, Any], since: date) -> list[str]:
    """Names of extra submission pages whose date range overlaps [since, today]."""
    files = submissions.get("filings", {}).get("files", [])
    return [f["name"] for f in files if date.fromisoformat(f["filingTo"]) >= since]


def select_filings(
    records: Iterable[FilingRecord], forms: Sequence[str], since: date
) -> list[FilingRecord]:
    """Keep the given forms filed on or after `since`, de-duplicated, newest first."""
    wanted = set(forms)
    unique = {r.accession: r for r in records if r.form in wanted and r.filing_date >= since}
    return sorted(unique.values(), key=lambda r: r.filing_date, reverse=True)


def window_start(today: date, years_back: int) -> date:
    """First filing date in scope: the same calendar day `years_back` years ago."""
    return date(today.year - years_back, today.month, min(today.day, 28))


def accession_no_dashes(accession: str) -> str:
    return accession.replace("-", "")


def find_annual_report(items: list[dict[str, Any]], primary_doc: str | None) -> str | None:
    """Pick Exhibit 13 from a filing's index.json: the largest HTML file besides the 10-K.

    File names follow no standard (`dex13.htm`, `_d2.htm`), but the annual report is always
    far larger than any other exhibit. `R12.htm`-style files are XBRL viewer pages.
    """
    candidates = [
        (int(item.get("size") or 0), item["name"])
        for item in items
        if item["name"].lower().endswith((".htm", ".html"))
        and item["name"] != primary_doc
        and not re.fullmatch(r"R\d+\.htm", item["name"])
    ]
    return max(candidates)[1] if candidates else None


def _split_items(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def _optional_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None
