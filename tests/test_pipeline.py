"""End-to-end ingestion against mocked SEC endpoints: correctness and idempotency."""

from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
import respx

from secdelta.config import AppSettings, PathSettings, RetrySettings, SecSettings
from secdelta.ingest.client import EdgarClient
from secdelta.ingest.pipeline import Company, Ingestor, load_universe
from secdelta.storage.bronze import BronzeStore
from secdelta.storage.warehouse import Warehouse
from tests.conftest import TEST_USER_AGENT, CountingLimiter, load_fixture

RUN_DATE = date(2026, 12, 3)
DATA = "https://data.sec.gov"
WWW = "https://www.sec.gov"
AAPL = Company(ticker="AAPL", name="Apple Inc.", sector="tech")
JPM = Company(ticker="JPM", name="JPMorgan Chase & Co.", sector="banks")


def mock_sec() -> dict[str, respx.Route]:
    routes = {
        "tickers": respx.get(f"{WWW}/files/company_tickers.json").respond(
            json=load_fixture("company_tickers.json")
        ),
        "aapl_subs": respx.get(f"{DATA}/submissions/CIK0000320193.json").respond(
            json=load_fixture("submissions_CIK0000320193.json")
        ),
        "jpm_subs": respx.get(f"{DATA}/submissions/CIK0000019617.json").respond(
            json=load_fixture("submissions_CIK0000019617.json")
        ),
        "jpm_page1": respx.get(f"{DATA}/submissions/CIK0000019617-submissions-001.json").respond(
            json=load_fixture("CIK0000019617-submissions-001.json")
        ),
        "jpm_page2": respx.get(f"{DATA}/submissions/CIK0000019617-submissions-002.json").respond(
            500
        ),
        "facts": respx.get(url__regex=rf"{DATA}/api/xbrl/companyfacts/CIK\d{{10}}\.json").respond(
            json={"facts": {}}
        ),
        "docs": respx.get(url__regex=rf"{WWW}/Archives/edgar/data/\d+/\d{{18}}/.+").mock(
            side_effect=lambda request: httpx.Response(200, text=f"<html>{request.url}</html>")
        ),
    }
    return routes


@pytest.fixture
def env(tmp_path: Path):
    settings = AppSettings(
        sec=SecSettings(retry=RetrySettings(max_attempts=2, backoff_initial_seconds=0.01)),
        paths=PathSettings(bronze_dir=tmp_path / "bronze", warehouse=tmp_path / "wh.duckdb"),
    )
    client = EdgarClient(
        TEST_USER_AGENT, CountingLimiter(), settings.sec.retry, sleep=lambda s: None
    )  # type: ignore[arg-type]
    warehouse = Warehouse(settings.paths.warehouse)
    store = BronzeStore(settings.paths.bronze_dir)

    def make_ingestor(run_date: date = RUN_DATE) -> Ingestor:
        return Ingestor(
            client,
            store,
            warehouse,
            settings,
            run_date,
            now=lambda: datetime(2026, 12, 3, 12, tzinfo=UTC),
        )

    yield make_ingestor, warehouse, store
    client.close()
    warehouse.close()


@respx.mock
def test_ingest_downloads_10k_docs_snapshots_and_facts(env):
    make_ingestor, warehouse, store = env
    routes = mock_sec()

    summary = make_ingestor().run([AAPL, JPM])

    assert summary.companies_ok == ["AAPL", "JPM"]
    assert summary.outcomes[("filing_doc", "downloaded")] == 6  # 3 AAPL + 3 JPM 10-Ks
    assert routes["jpm_page1"].called
    assert not routes["jpm_page2"].called  # outside the window, never requested
    assert routes["facts"].call_count == 2

    doc = store.filing_doc_path(320193, "0000320193-25-000079", "aapl-20250927.htm")
    assert doc.exists()
    url = routes["docs"].calls[0].request.url
    assert "/Archives/edgar/data/320193/000032019325000079/" in str(url)

    index = warehouse.con.execute(
        "SELECT ticker, form, COUNT(*) FROM filing_index GROUP BY 1, 2 ORDER BY 1, 2"
    ).fetchall()
    assert index == [("AAPL", "10-K", 3), ("AAPL", "10-K/A", 1), ("JPM", "10-K", 3)]
    amendment_doc = store.filing_doc_path(320193, "0000320193-24-000130", "aapl-20240928a.htm")
    assert not amendment_doc.exists()  # indexed, not downloaded (MVP)


@respx.mock
def test_rerun_same_day_downloads_nothing_and_adds_no_rows(env):
    make_ingestor, warehouse, _ = env
    routes = mock_sec()
    make_ingestor().run([AAPL, JPM])
    calls_after_first = {name: r.call_count for name, r in routes.items()}
    manifest_rows = warehouse.con.execute("SELECT COUNT(*) FROM bronze_manifest").fetchone()
    index_rows = warehouse.con.execute("SELECT COUNT(*) FROM filing_index").fetchone()

    summary = make_ingestor().run([AAPL, JPM])

    assert {name: r.call_count for name, r in routes.items()} == calls_after_first
    assert summary.outcomes[("filing_doc", "cached")] == 6
    assert sum(n for (_, outcome), n in summary.outcomes.items() if outcome == "downloaded") == 0
    assert warehouse.con.execute("SELECT COUNT(*) FROM bronze_manifest").fetchone() == manifest_rows
    assert warehouse.con.execute("SELECT COUNT(*) FROM filing_index").fetchone() == index_rows


@respx.mock
def test_next_day_refreshes_submissions_but_not_docs_or_facts(env):
    make_ingestor, _, store = env
    routes = mock_sec()
    make_ingestor().run([AAPL])

    summary = make_ingestor(date(2026, 12, 4)).run([AAPL])

    assert routes["aapl_subs"].call_count == 2  # new dated snapshot
    assert store.submissions_path(320193, date(2026, 12, 4), "CIK0000320193.json").exists()
    assert summary.outcomes[("filing_doc", "downloaded")] == 0
    assert routes["facts"].call_count == 1  # no new 10-K -> facts not refetched


@respx.mock
def test_missing_document_is_recorded_not_silently_skipped(env):
    make_ingestor, warehouse, _ = env
    # respx uses the first matching route, so register the 404 before the catch-all.
    respx.get(f"{WWW}/Archives/edgar/data/320193/000032019323000106/aapl-20230930.htm").respond(404)
    mock_sec()

    summary = make_ingestor().run([AAPL])

    assert summary.companies_ok == ["AAPL"]
    assert summary.outcomes[("filing_doc", "not_found")] == 1
    row = warehouse.con.execute(
        "SELECT status, http_status FROM bronze_manifest WHERE accession = ?",
        ["0000320193-23-000106"],
    ).fetchone()
    assert row == ("not_found", 404)


@respx.mock
def test_one_company_failing_does_not_stop_the_others(env):
    make_ingestor, _, _ = env
    mock_sec()
    respx.get(f"{DATA}/submissions/CIK0000320193.json").respond(500)
    unknown = Company(ticker="ZZZZ", name="Nope", sector="tech")

    summary = make_ingestor().run([AAPL, unknown, JPM])

    assert summary.companies_ok == ["JPM"]
    assert set(summary.companies_failed) == {"AAPL", "ZZZZ"}
    assert "not found in SEC ticker map" in summary.companies_failed["ZZZZ"]


def test_universe_file_loads():
    companies = load_universe(Path("config/companies.csv"))
    assert len(companies) == 30
    assert {c.sector for c in companies} == {"tech", "banks"}
    assert len({c.ticker for c in companies}) == 30
