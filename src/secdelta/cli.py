"""Command-line entry point: `secdelta ingest`, `secdelta status`."""

import logging
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from secdelta.config import DEFAULT_CONFIG_PATH, load_secrets, load_settings
from secdelta.ingest.client import EdgarClient
from secdelta.ingest.pipeline import Ingestor, load_universe
from secdelta.ingest.rate_limiter import TokenBucketRateLimiter
from secdelta.storage.bronze import BronzeStore
from secdelta.storage.warehouse import Warehouse

app = typer.Typer(help="SEC filing change detection pipeline.", no_args_is_help=True)

ConfigOption = Annotated[Path, typer.Option(help="Path to settings.yaml")]


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


@app.command()
def ingest(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    tickers: Annotated[
        str | None, typer.Option(help="Comma-separated subset, e.g. AAPL,JPM")
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Download the universe's filings into the bronze layer (incremental)."""
    _setup_logging(verbose)
    settings = load_settings(config)
    secrets = load_secrets()

    companies = load_universe(settings.ingest.universe_file)
    if tickers:
        wanted = {t.strip().upper() for t in tickers.split(",")}
        companies = [c for c in companies if c.ticker.upper() in wanted]
        missing = wanted - {c.ticker.upper() for c in companies}
        if missing:
            raise typer.BadParameter(f"Not in universe file: {', '.join(sorted(missing))}")

    limiter = TokenBucketRateLimiter(
        settings.sec.max_requests_per_second, settings.sec.burst_capacity
    )
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        with EdgarClient(
            secrets.sec_user_agent,
            limiter,
            settings.sec.retry,
            settings.sec.timeout_seconds,
        ) as client:
            ingestor = Ingestor(
                client, BronzeStore(settings.paths.bronze_dir), warehouse, settings, date.today()
            )
            summary = ingestor.run(companies)
    finally:
        warehouse.close()

    typer.echo(f"\nCompanies ok: {len(summary.companies_ok)}/{len(companies)}")
    for (kind, outcome), n in sorted(summary.outcomes.items()):
        typer.echo(f"  {kind:<13} {outcome:<11} {n}")
    for ticker, reason in summary.companies_failed.items():
        typer.echo(f"  FAILED {ticker}: {reason}", err=True)
    if summary.companies_failed:
        raise typer.Exit(code=1)


@app.command()
def status(config: ConfigOption = DEFAULT_CONFIG_PATH) -> None:
    """Show what is in the bronze manifest and filing index."""
    settings = load_settings(config)
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        typer.echo("bronze_manifest (kind, status, rows):")
        for row in warehouse.manifest_counts():
            typer.echo(f"  {row[0]:<13} {row[1]:<11} {row[2]}")
        typer.echo("filing_index (ticker, form, filings):")
        for row in warehouse.filing_counts():
            typer.echo(f"  {row[0]:<6} {row[1]:<7} {row[2]}")
    finally:
        warehouse.close()


if __name__ == "__main__":
    app()
