from datetime import date

from secdelta.ingest.discovery import (
    find_annual_report,
    pages_to_fetch,
    parse_filings_block,
    parse_ticker_map,
    select_filings,
    window_start,
)
from tests.conftest import load_fixture

SINCE = date(2021, 12, 3)


def test_ticker_map_resolves_cik():
    tickers = parse_ticker_map(load_fixture("company_tickers.json"))
    assert tickers["AAPL"].cik == 320193
    assert tickers["JPM"].cik == 19617


def test_parse_block_handles_empty_report_date():
    recent = load_fixture("submissions_CIK0000320193.json")["filings"]["recent"]
    records = parse_filings_block(recent, 320193)
    assert len(records) == 7
    eight_k = next(r for r in records if r.form == "8-K")
    assert eight_k.report_date is None


def test_select_keeps_only_in_scope_forms_within_window():
    recent = load_fixture("submissions_CIK0000320193.json")["filings"]["recent"]
    selected = select_filings(parse_filings_block(recent, 320193), ["10-K"], SINCE)
    assert [r.accession for r in selected] == [
        "0000320193-25-000079",
        "0000320193-24-000123",
        "0000320193-23-000106",
    ]  # newest first; 10-Q, 8-K, 10-K/A and the 2019 10-K are excluded


def test_select_can_include_amendments():
    recent = load_fixture("submissions_CIK0000320193.json")["filings"]["recent"]
    selected = select_filings(parse_filings_block(recent, 320193), ["10-K", "10-K/A"], SINCE)
    assert "10-K/A" in {r.form for r in selected}


def test_select_deduplicates_by_accession():
    recent = load_fixture("submissions_CIK0000320193.json")["filings"]["recent"]
    records = parse_filings_block(recent, 320193)
    assert len(select_filings(records + records, ["10-K"], SINCE)) == 3


def test_only_pages_overlapping_the_window_are_fetched():
    submissions = load_fixture("submissions_CIK0000019617.json")
    assert pages_to_fetch(submissions, SINCE) == ["CIK0000019617-submissions-001.json"]


def test_bank_10ks_found_only_after_reading_extra_page():
    submissions = load_fixture("submissions_CIK0000019617.json")
    recent_only = parse_filings_block(submissions["filings"]["recent"], 19617)
    assert len(select_filings(recent_only, ["10-K"], SINCE)) == 1

    page = load_fixture("CIK0000019617-submissions-001.json")
    with_pages = recent_only + parse_filings_block(page, 19617)
    assert len(select_filings(with_pages, ["10-K"], SINCE)) == 3  # 2017 one is out of window


def test_window_start():
    assert window_start(date(2026, 12, 3), 5) == date(2021, 12, 3)
    assert window_start(date(2028, 2, 29), 1) == date(2027, 2, 28)  # leap day is safe


def test_find_annual_report_picks_largest_exhibit():
    items = [
        {"name": "bank-10k.htm", "size": "900000"},
        {"name": "bank-10k_d2.htm", "size": "5000000"},
        {"name": "R14.htm", "size": "9000000"},
        {"name": "ex21.htm", "size": "4000"},
        {"name": "logo.jpg", "size": "99999999"},
    ]
    assert find_annual_report(items, "bank-10k.htm") == "bank-10k_d2.htm"
    assert find_annual_report(items[:1], "bank-10k.htm") is None
