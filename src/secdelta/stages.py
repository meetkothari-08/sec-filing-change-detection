"""One function per pipeline stage, shared by the CLI and the Dagster assets.

Each stage opens and closes its own DuckDB connection. DuckDB allows one writer at a
time, and dbt (run as a subprocess in `transform`) needs to open the same file, so no
stage keeps a connection open across stages.

Daily order:  ingest -> parse -> detect -> transform (dbt) -> alerts -> digest
"""

import json
import logging
import os
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from secdelta.config import AppSettings, load_optional_secrets, load_secrets
from secdelta.detect.alerts import load_alert_rules, run_alerts
from secdelta.detect.classifier import ChangeClassifier
from secdelta.detect.digest import build_digest, default_since, send_to_slack, write_digest
from secdelta.detect.embeddings import make_embedder
from secdelta.detect.pipeline import ChangeDetector, DetectSummary
from secdelta.ingest.client import EdgarClient
from secdelta.ingest.pipeline import Ingestor, IngestSummary, load_universe
from secdelta.ingest.rate_limiter import TokenBucketRateLimiter
from secdelta.llm.cache import LLMCache
from secdelta.llm.provider import AnthropicProvider
from secdelta.parse.pipeline import Parser, ParseSummary
from secdelta.storage.bronze import BronzeStore
from secdelta.storage.silver import record_run
from secdelta.storage.warehouse import Warehouse

logger = logging.getLogger(__name__)

DBT_DIR = Path("dbt")


def ingest(settings: AppSettings, tickers: list[str] | None = None) -> IngestSummary:
    secrets = load_secrets()
    companies = load_universe(settings.ingest.universe_file)
    if tickers:
        wanted = {t.upper() for t in tickers}
        companies = [c for c in companies if c.ticker.upper() in wanted]
    limiter = TokenBucketRateLimiter(
        settings.sec.max_requests_per_second, settings.sec.burst_capacity
    )
    warehouse = Warehouse(settings.paths.warehouse)
    started = datetime.now(UTC)
    try:
        with EdgarClient(
            secrets.sec_user_agent, limiter, settings.sec.retry, settings.sec.timeout_seconds
        ) as client:
            summary = Ingestor(
                client, BronzeStore(settings.paths.bronze_dir), warehouse, settings, date.today()
            ).run(companies)
        downloaded = sum(
            n for (k, o), n in summary.outcomes.items() if k == "filing_doc" and o == "downloaded"
        )
        record_run(
            warehouse.con,
            "ingest",
            started,
            datetime.now(UTC),
            downloaded,
            {
                "companies_ok": len(summary.companies_ok),
                "companies_failed": summary.companies_failed,
            },
        )
    finally:
        warehouse.close()
    return summary


def parse(settings: AppSettings) -> ParseSummary:
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        return Parser(warehouse, BronzeStore(settings.paths.bronze_dir), settings).run()
    finally:
        warehouse.close()


def detect(settings: AppSettings, use_llm: bool | None = None) -> DetectSummary:
    """Align and score; label changes with the LLM when it is enabled and a key is set."""
    use_llm = settings.llm.enabled if use_llm is None else use_llm
    api_key = load_optional_secrets().anthropic_api_key
    if use_llm and not api_key:
        logger.warning("ANTHROPIC_API_KEY is not set: comparing filings without LLM labels")
        use_llm = False
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        classifier = None
        if use_llm:
            provider = AnthropicProvider(settings.llm, api_key)
            classifier = ChangeClassifier(provider, LLMCache(warehouse.con), settings.llm)
        return ChangeDetector(
            warehouse, settings, make_embedder(settings.embeddings), classifier
        ).run()
    finally:
        warehouse.close()


def transform(settings: AppSettings, command: str = "build") -> None:
    """Run dbt (silver -> gold) with thresholds passed from config/settings.yaml."""
    dbt_vars = {
        "anomaly_z": settings.financials.anomaly_z,
        "min_history_points": settings.financials.min_history_points,
        "min_sector_peers": settings.financials.min_sector_peers,
    }
    env = {**os.environ, "SECDELTA_WAREHOUSE": str(Path(settings.paths.warehouse).resolve())}
    dbt = Path(sys.executable).with_name("dbt.exe" if os.name == "nt" else "dbt")
    cmd = [
        str(dbt) if dbt.exists() else "dbt",
        command,
        "--project-dir",
        str(DBT_DIR),
        "--profiles-dir",
        str(DBT_DIR),
        "--vars",
        json.dumps(dbt_vars),
    ]
    if command == "build":
        # fact_alerts is written by the alerts stage, which runs after dbt; test it there.
        cmd += ["--exclude", "source:pipeline.fact_alerts"]
    logger.info("running %s", " ".join(cmd))
    subprocess.run(cmd, check=True, env=env)


def alerts(settings: AppSettings) -> int:
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        return run_alerts(warehouse.con, load_alert_rules(settings.alerts.rules_file))
    finally:
        warehouse.close()


def digest(settings: AppSettings, days: int = 1, send: bool = False) -> Path:
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        today = date.today()
        text = build_digest(
            warehouse.con,
            settings.alerts.watchlist,
            default_since(today, days),
            settings.alerts.digest_min_materiality,
        )
    finally:
        warehouse.close()
    path = write_digest(text, settings.alerts.digest_dir, today)
    if send:
        webhook = load_optional_secrets().slack_webhook_url
        if not webhook:
            raise RuntimeError("--send needs SLACK_WEBHOOK_URL in .env")
        send_to_slack(text, webhook)
    return path


def run_daily(settings: AppSettings, send_digest: bool = False) -> None:
    ingest(settings)
    parse(settings)
    detect(settings)
    transform(settings)
    alerts(settings)
    digest(settings, days=1, send=send_digest)
