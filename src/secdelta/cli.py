"""Command-line entry point. Each command runs one pipeline stage (see stages.py).

secdelta ingest [--tickers AAPL,JPM]   bronze: download filings (SEC rate-limited)
secdelta parse                         silver: sections, risk units, XBRL, 8-K items
secdelta detect [--no-llm]             alignment, section scores, LLM labels
secdelta transform                     dbt build: gold star schema + tests
secdelta alerts                        combined alerts from gold tables
secdelta digest [--days 1] [--send]    watchlist digest (file; Slack only with --send)
secdelta run-daily                     all of the above in order
secdelta status                        row counts per layer
"""

import logging
from pathlib import Path
from typing import Annotated

import typer

from secdelta import stages
from secdelta.config import DEFAULT_CONFIG_PATH, AppSettings, load_settings
from secdelta.parse.pipeline import extraction_success_rate
from secdelta.storage.warehouse import Warehouse

app = typer.Typer(help="SEC filing change detection pipeline.", no_args_is_help=True)

ConfigOption = Annotated[Path, typer.Option(help="Path to settings.yaml")]
VerboseOption = Annotated[bool, typer.Option("--verbose", "-v")]


def _setup(config: Path, verbose: bool) -> AppSettings:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return load_settings(config)


@app.command()
def ingest(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    tickers: Annotated[
        str | None, typer.Option(help="Comma-separated subset, e.g. AAPL,JPM")
    ] = None,
    verbose: VerboseOption = False,
) -> None:
    """Download the universe's filings into the bronze layer (incremental)."""
    settings = _setup(config, verbose)
    wanted = [t.strip() for t in tickers.split(",")] if tickers else None
    summary = stages.ingest(settings, wanted)
    typer.echo(f"\nCompanies ok: {len(summary.companies_ok)}")
    for (kind, outcome), n in sorted(summary.outcomes.items()):
        typer.echo(f"  {kind:<13} {outcome:<11} {n}")
    for ticker, reason in summary.companies_failed.items():
        typer.echo(f"  FAILED {ticker}: {reason}", err=True)
    if summary.companies_failed:
        raise typer.Exit(code=1)


@app.command()
def parse(config: ConfigOption = DEFAULT_CONFIG_PATH, verbose: VerboseOption = False) -> None:
    """Parse bronze filings into silver tables."""
    settings = _setup(config, verbose)
    summary = stages.parse(settings)
    typer.echo(
        f"\nFilings parsed: {summary.filings_parsed} (skipped, already parsed: "
        f"{summary.filings_skipped})"
    )
    typer.echo(f"Section status this run: {dict(summary.section_status)}")
    typer.echo(f"XBRL facts: {summary.xbrl_facts}  8-K items: {summary.events}")
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        ok, total = extraction_success_rate(warehouse.con)
    finally:
        warehouse.close()
    if total:
        typer.echo(
            f"Extraction success rate (all parsed sections): {ok}/{total} = {ok / total:.1%}"
        )
    for key, reason in summary.failures.items():
        typer.echo(f"  FAILED {key}: {reason}", err=True)


@app.command()
def detect(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Alignment only (no API calls)")] = False,
    verbose: VerboseOption = False,
) -> None:
    """Align each 10-K with the prior one, score sections, label changes."""
    settings = _setup(config, verbose)
    s = stages.detect(settings, use_llm=False if no_llm else None)
    typer.echo(f"\nPairs aligned: {s.pairs_aligned} (skipped, unchanged config: {s.pairs_skipped})")
    typer.echo(f"Change types: {dict(s.change_types)}")
    typer.echo(
        f"LLM: {s.units_sent_to_llm} calls, {s.llm_cache_hits} cache hits, "
        f"{s.llm_failures} failures, {s.llm_skipped_cap} skipped by cap, "
        f"{s.input_tokens:,} in / {s.output_tokens:,} out tokens, ${s.cost_usd:.2f}"
    )


@app.command()
def transform(config: ConfigOption = DEFAULT_CONFIG_PATH, verbose: VerboseOption = False) -> None:
    """Build the gold star schema with dbt and run its tests."""
    stages.transform(_setup(config, verbose))


@app.command()
def alerts(config: ConfigOption = DEFAULT_CONFIG_PATH, verbose: VerboseOption = False) -> None:
    """Evaluate combined alert rules over the gold tables."""
    typer.echo(f"Alerts: {stages.alerts(_setup(config, verbose))}")


@app.command()
def digest(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    days: Annotated[int, typer.Option(help="Look-back window in days")] = 1,
    send: Annotated[bool, typer.Option("--send", help="Also post to Slack")] = False,
    verbose: VerboseOption = False,
) -> None:
    """Write the watchlist digest (and post it to Slack with --send)."""
    path = stages.digest(_setup(config, verbose), days=days, send=send)
    typer.echo(f"Digest written to {path}")


@app.command("run-daily")
def run_daily(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    send: Annotated[bool, typer.Option("--send", help="Post the digest to Slack")] = False,
    verbose: VerboseOption = False,
) -> None:
    """Run every stage in order (what the Dagster schedule does)."""
    stages.run_daily(_setup(config, verbose), send_digest=send)


@app.command()
def status(config: ConfigOption = DEFAULT_CONFIG_PATH) -> None:
    """Row counts per layer."""
    settings = load_settings(config)
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        typer.echo("bronze_manifest (kind, status, rows):")
        for row in warehouse.manifest_counts():
            typer.echo(f"  {row[0]:<13} {row[1]:<11} {row[2]}")
        tables = [
            "filing_index",
            "silver_sections",
            "silver_risk_units",
            "silver_xbrl_facts",
            "silver_events",
            "silver_unit_changes",
            "silver_change_labels",
            "fact_alerts",
        ]
        typer.echo("tables:")
        for table in tables:
            n = warehouse.con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            typer.echo(f"  {table:<22} {n}")
    finally:
        warehouse.close()


if __name__ == "__main__":
    app()
