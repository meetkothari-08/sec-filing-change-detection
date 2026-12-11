"""Dagster assets and the daily schedule:  dagster dev -f orchestration/definitions.py

Each asset is one pipeline stage; the dependency graph mirrors the medallion layers:

    bronze_filings -> silver_tables -> text_changes -> gold_warehouse -> alerts -> digest

Assets call the same functions as the CLI (secdelta.stages), so there is one
implementation of each stage. Stages are incremental, so a re-run or a backfill of the
same day does no duplicate work.
"""

from dagster import (
    AssetExecutionContext,
    Definitions,
    ScheduleDefinition,
    asset,
    define_asset_job,
)

from secdelta import stages
from secdelta.config import load_settings


def _settings():
    return load_settings()


@asset(group_name="bronze", description="New SEC filings, snapshots and XBRL facts (rate-limited).")
def bronze_filings(context: AssetExecutionContext) -> None:
    summary = stages.ingest(_settings())
    context.add_output_metadata(
        {
            "companies_ok": len(summary.companies_ok),
            "companies_failed": len(summary.companies_failed),
        }
    )
    if summary.companies_failed:
        context.log.warning(f"failed companies: {summary.companies_failed}")


@asset(
    deps=[bronze_filings],
    group_name="silver",
    description="Sections, risk units, XBRL facts, 8-K items.",
)
def silver_tables(context: AssetExecutionContext) -> None:
    summary = stages.parse(_settings())
    context.add_output_metadata(
        {
            "filings_parsed": summary.filings_parsed,
            "section_status": str(dict(summary.section_status)),
            "failures": len(summary.failures),
        }
    )


@asset(
    deps=[silver_tables],
    group_name="detect",
    description="Unit alignment, section scores, LLM labels.",
)
def text_changes(context: AssetExecutionContext) -> None:
    s = stages.detect(_settings())
    context.add_output_metadata(
        {
            "pairs_aligned": s.pairs_aligned,
            "llm_calls": s.units_sent_to_llm,
            "llm_cache_hits": s.llm_cache_hits,
            "llm_cost_usd": round(s.cost_usd, 4),
        }
    )


@asset(deps=[text_changes], group_name="gold", description="dbt build: star schema + tests.")
def gold_warehouse() -> None:
    stages.transform(_settings())


@asset(
    deps=[gold_warehouse],
    group_name="serve",
    description="Combined alerts from config/alert_rules.yaml.",
)
def alerts(context: AssetExecutionContext) -> None:
    context.add_output_metadata({"alerts": stages.alerts(_settings())})


@asset(
    deps=[alerts],
    group_name="serve",
    description="Watchlist digest file (Slack disabled by default).",
)
def digest(context: AssetExecutionContext) -> None:
    path = stages.digest(_settings(), days=1, send=False)
    context.add_output_metadata({"path": str(path)})


daily_job = define_asset_job("daily_pipeline", selection="*")

# 06:30 New York time: after the previous day's late EDGAR filings are published.
daily_schedule = ScheduleDefinition(
    job=daily_job, cron_schedule="30 6 * * *", execution_timezone="America/New_York"
)

defs = Definitions(
    assets=[bronze_filings, silver_tables, text_changes, gold_warehouse, alerts, digest],
    jobs=[daily_job],
    schedules=[daily_schedule],
)
