"""Whole pipeline on synthetic filings: bronze -> silver -> changes -> dbt gold -> alerts,
digest, evaluation and dashboard queries. No network; the LLM is a keyword fake.

The dbt part runs `dbt build` in a subprocess (~20s) and is skipped if dbt is missing.
"""

import importlib.util
import json
import shutil
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import pytest

from secdelta import stages
from secdelta.config import (
    AlertSettings,
    AlignmentSettings,
    AppSettings,
    EmbeddingSettings,
    IngestSettings,
    ParseSettings,
    PathSettings,
)
from secdelta.detect.alerts import load_alert_rules, run_alerts
from secdelta.detect.classifier import ChangeClassifier
from secdelta.detect.digest import build_digest
from secdelta.detect.embeddings import HashingEmbedder
from secdelta.detect.pipeline import ChangeDetector
from secdelta.evaluation.labels import PairLabel, UnitLabel, append_label
from secdelta.evaluation.runner import run_evaluation, write_results
from secdelta.llm.cache import LLMCache
from secdelta.llm.provider import LLMResponse
from secdelta.parse.pipeline import Parser
from secdelta.storage.bronze import BronzeStore
from secdelta.storage.warehouse import FilingIndexRow, ManifestRow, Warehouse
from tests.filing_builder import CURRENT_RISKS, PRIOR_RISKS, build_10k, build_companyfacts

CIK = "0000320193"
PRIOR = (
    "0000320193-24-000123",
    date(2024, 11, 1),
    date(2024, 9, 28),
    "ex-20240928.htm",
    PRIOR_RISKS,
)
CURRENT = (
    "0000320193-25-000079",
    date(2025, 10, 31),
    date(2025, 9, 27),
    "ex-20250927.htm",
    CURRENT_RISKS,
)
NOW = datetime(2025, 11, 20, 12, tzinfo=UTC)
HAS_DBT = importlib.util.find_spec("dbt") is not None and (
    shutil.which("dbt")
    or Path(sys.executable).with_name("dbt.exe").exists()
    or Path(sys.executable).with_name("dbt").exists()
)


class KeywordProvider:
    """Labels by keyword and quotes real substrings, like a well-behaved model."""

    model = "keyword-fake"

    def __init__(self) -> None:
        self.calls = 0

    def complete_json(self, system: str, user: str, schema: dict) -> LLMResponse:
        self.calls += 1
        data = json.loads(user)
        current, prior = data["current_text"], data["prior_text"]
        if current and "artificial intelligence" in current:
            label = (
                "ai_technology",
                "high",
                "Adds a new risk about artificial intelligence.",
                None,
                current[:60],
            )
        elif current and "tariffs" in current:
            label = (
                "supply_chain",
                "medium",
                "Adds tariff costs to the supplier risk.",
                prior[:40],
                "New tariffs on components",
            )
        else:
            label = ("other", "low", "Removes the receivables credit risk.", prior[:30], None)
        category, materiality, summary, old, new = label
        payload = {
            "change_type": data["change_type"],
            "category": category,
            "summary": summary,
            "materiality": materiality,
            "evidence_old": old,
            "evidence_new": new,
        }
        return LLMResponse(json.dumps(payload), 500, 80, self.model)


@pytest.fixture
def env(tmp_path):
    universe = tmp_path / "companies.csv"
    universe.write_text("ticker,name,sector,industry\nAAPL,Example Corp.,tech,consumer_hardware\n")
    settings = AppSettings(
        ingest=IngestSettings(universe_file=universe),
        paths=PathSettings(bronze_dir=tmp_path / "bronze", warehouse=tmp_path / "wh.duckdb"),
        parse=ParseSettings(min_section_chars=200),
        embeddings=EmbeddingSettings(backend="hashing", hashing_dim=2048),
        alignment=AlignmentSettings(modified_threshold=0.5),
        alerts=AlertSettings(watchlist=["AAPL"], digest_dir=tmp_path / "digests"),
    )
    warehouse = Warehouse(settings.paths.warehouse)
    store = BronzeStore(settings.paths.bronze_dir)
    seed_bronze(warehouse, store)
    yield settings, warehouse, store, tmp_path
    warehouse.close()


def seed_bronze(warehouse: Warehouse, store: BronzeStore) -> None:
    """Put two 10-Ks, company facts and a submissions snapshot into bronze, as ingest would."""
    for accession, filed, period, doc, risks in (PRIOR, CURRENT):
        path = store.filing_doc_path(CIK, accession, doc)
        result = store.write_once(path, build_10k(period.year, risks).encode())
        warehouse.record_fetch(
            ManifestRow(
                path=path.as_posix(),
                url="https://example/" + doc,
                kind="filing_doc",
                cik=CIK,
                accession=accession,
                status="downloaded",
                http_status=200,
                sha256=result.sha256,
                n_bytes=result.n_bytes,
                fetched_at=NOW,
            )
        )
        warehouse.upsert_filings(
            [
                FilingIndexRow(
                    accession=accession,
                    cik=CIK,
                    ticker="AAPL",
                    form="10-K",
                    is_amendment=False,
                    filing_date=filed,
                    report_date=period,
                    primary_doc=doc,
                    discovered_at=NOW,
                )
            ]
        )
    store.write_once(
        store.companyfacts_path(CIK, date(2025, 11, 20)), json.dumps(build_companyfacts()).encode()
    )
    submissions = {
        "cik": "320193",
        "filings": {
            "files": [],
            "recent": {
                "accessionNumber": ["0000320193-25-000090", "0000320193-25-000085", CURRENT[0]],
                "filingDate": ["2025-11-15", "2025-10-30", "2025-10-31"],
                "reportDate": ["", "", "2025-09-27"],
                "form": ["8-K", "8-K", "10-K"],
                "primaryDocument": ["a.htm", "b.htm", CURRENT[3]],
                "items": ["5.02,9.01", "2.02,9.01", ""],
            },
        },
    }
    store.write_once(
        store.submissions_path(CIK, date(2025, 11, 20), "CIK0000320193.json"),
        json.dumps(submissions).encode(),
    )


def run_silver_and_detect(settings, warehouse, store):
    Parser(warehouse, store, settings, now=lambda: NOW).run()
    provider = KeywordProvider()
    classifier = ChangeClassifier(provider, LLMCache(warehouse.con), settings.llm)
    detector = ChangeDetector(
        warehouse, settings, HashingEmbedder(2048), classifier, now=lambda: NOW
    )
    return detector.run(), provider


def test_parse_builds_silver_tables(env):
    settings, warehouse, store, _ = env
    summary = Parser(warehouse, store, settings, now=lambda: NOW).run()
    con = warehouse.con
    assert summary.filings_parsed == 2
    assert dict(summary.section_status) == {"ok": 2}
    assert (
        con.execute(
            "SELECT COUNT(*) FROM silver_risk_units WHERE accession = ?", [CURRENT[0]]
        ).fetchone()[0]
        == 6
    )  # intro + 5 risks
    assert con.execute("SELECT COUNT(*) FROM silver_events").fetchone()[0] == 4
    assert (
        con.execute(
            "SELECT value FROM silver_xbrl_facts WHERE metric = 'cash_and_equivalents' "
            "AND fiscal_year = 2025"
        ).fetchone()[0]
        == 25.0
    )
    # second run: nothing to re-parse
    assert Parser(warehouse, store, settings).run().filings_skipped == 2


def test_detect_finds_each_change_type_and_is_incremental(env):
    settings, warehouse, store, _ = env
    summary, provider = run_silver_and_detect(settings, warehouse, store)
    assert summary.pairs_aligned == 1
    assert dict(summary.change_types) == {"unchanged": 4, "modified": 1, "added": 1, "removed": 1}
    assert provider.calls == 3  # only the 3 non-unchanged units reach the LLM
    labels = dict(
        warehouse.con.execute("SELECT change_type, category FROM silver_change_labels").fetchall()
    )
    assert labels == {"added": "ai_technology", "modified": "supply_chain", "removed": "other"}
    assert warehouse.con.execute(
        "SELECT bool_and(evidence_verified) FROM silver_change_labels"
    ).fetchone()[0]

    again = ChangeDetector(
        warehouse,
        settings,
        HashingEmbedder(2048),
        ChangeClassifier(provider, LLMCache(warehouse.con), settings.llm),
    ).run()
    assert again.pairs_skipped == 1 and again.pairs_aligned == 0
    assert provider.calls == 3


def test_new_parser_version_realigns(env):
    settings, warehouse, store, _ = env
    run_silver_and_detect(settings, warehouse, store)
    bumped = settings.model_copy(
        update={"parse": settings.parse.model_copy(update={"parser_version": "next"})}
    )
    summary = ChangeDetector(warehouse, bumped, HashingEmbedder(2048)).run()
    assert (summary.pairs_aligned, summary.pairs_skipped) == (1, 0)


def test_filing_is_not_compared_when_the_prior_extraction_failed(env):
    settings, warehouse, store, _ = env
    Parser(warehouse, store, settings, now=lambda: NOW).run()
    warehouse.con.execute(
        "UPDATE silver_sections SET status = 'low_confidence' WHERE accession = ?", [PRIOR[0]]
    )
    summary = ChangeDetector(warehouse, settings, HashingEmbedder(2048)).run()
    assert summary.pairs_aligned == 0


@pytest.mark.skipif(not HAS_DBT, reason="dbt-duckdb not installed")
def test_gold_layer_alerts_digest_eval_and_dashboard(env):
    settings, warehouse, store, tmp_path = env
    run_silver_and_detect(settings, warehouse, store)
    warehouse.close()  # dbt needs the DuckDB file to itself

    stages.transform(settings)  # dbt build: models + all tests (raises if any test fails)

    rules = tmp_path / "rules.yaml"
    rules.write_text(
        "rules:\n"
        "  - name: ai_risk_and_cash_drop\n    severity: high\n    window_days: 120\n"
        "    min_signals: 2\n    signals:\n"
        "      - {type: text_change, categories: [ai_technology], change_types: [added]}\n"
        "      - {type: financial, metric: cash_and_equivalents, yoy_below: -0.40}\n"
        "      - {type: event, event_types: [officer_director_change]}\n"
    )
    wh = Warehouse(settings.paths.warehouse)
    con = wh.con
    try:
        assert run_alerts(con, load_alert_rules(rules), now=NOW) >= 1
        payload = json.loads(
            con.execute(
                "SELECT signals FROM fact_alerts ORDER BY anchor_date DESC LIMIT 1"
            ).fetchone()[0]
        )
        assert {s["kind"] for s in payload["signals"]} >= {"text_change", "financial", "event"}

        fin = con.execute(
            "SELECT yoy_pct FROM fact_financials WHERE metric = 'cash_and_equivalents' "
            "AND fiscal_year = 2025"
        ).fetchone()[0]
        assert fin == pytest.approx(-0.5)

        digest = build_digest(con, ["AAPL"], date(2025, 1, 1), "high")
        assert "artificial intelligence" in digest and "ai_risk_and_cash_drop" in digest

        labels_dir = tmp_path / "labels"
        append_label(
            labels_dir / "labels.jsonl",
            PairLabel(
                accession=CURRENT[0],
                prior_accession=PRIOR[0],
                labeler="test",
                units=[
                    UnitLabel(current_index=0, prior_index=0, change_type="unchanged"),
                    UnitLabel(current_index=1, prior_index=2, change_type="unchanged"),
                    UnitLabel(current_index=2, prior_index=1, change_type="unchanged"),
                    UnitLabel(
                        current_index=3, prior_index=3, change_type="modified", materiality="medium"
                    ),
                    UnitLabel(current_index=4, prior_index=4, change_type="unchanged"),
                    UnitLabel(
                        current_index=5, prior_index=None, change_type="added", materiality="high"
                    ),
                    UnitLabel(current_index=None, prior_index=5, change_type="removed"),
                ],
            ),
        )
        results = run_evaluation(con, settings, HashingEmbedder(2048), labels_dir, now=lambda: NOW)
        assert results["extraction"]["success_rate"] == 1.0
        assert results["alignment"]["accuracy"] == 1.0
        assert results["alignment"]["pairing_accuracy"] == 1.0
        assert results["materiality"]["embeddings_plus_llm"]["accuracy"] == 1.0
        assert results["financials"]["status"] == "not_measured"
        assert results["cost"]["pct_filtered_before_llm"] == pytest.approx(4 / 7)
        json_path, md_path = write_results(results, tmp_path / "results")
        assert "Not measured" in md_path.read_text(encoding="utf-8")
    finally:
        wh.close()

    sys.path.insert(0, str(Path("dashboard").resolve()))
    import queries as q

    ro = duckdb.connect(str(settings.paths.warehouse), read_only=True)
    try:
        assert q.daily_feed(ro, date(2025, 1, 1))["ticker"].tolist() == ["AAPL"]
        assert len(q.filing_changes(ro, CURRENT[0])) == 3
        assert q.rewrite_leaderboard(ro, 2025)["pct_changed"].iloc[0] > 0
        rising = q.rising_categories(q.sector_category_trend(ro, "tech"))
        assert set(rising["category"]) == {"ai_technology", "supply_chain"}
        assert "revenue" in q.available_metrics(ro, CIK)
    finally:
        ro.close()
