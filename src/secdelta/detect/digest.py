"""Daily digest for a watchlist: material text changes, alerts and high-severity 8-Ks.

Always written to data/digests/{date}.md. Posting to Slack happens only when the caller
explicitly asks (`secdelta digest --send`) and SLACK_WEBHOOK_URL is set, so a test or
backfill run can never message anyone by accident.
"""

import logging
from datetime import date, timedelta
from pathlib import Path

import duckdb
import httpx

logger = logging.getLogger(__name__)

MATERIALITY_RANK = {"high": 3, "medium": 2, "low": 1}


def build_digest(
    con: duckdb.DuckDBPyConnection,
    watchlist: list[str],
    since: date,
    min_materiality: str = "high",
) -> str:
    if not watchlist:
        return (
            "# SEC change digest\n\n"
            "Watchlist is empty (alerts.watchlist in config/settings.yaml).\n"
        )
    allowed = [m for m, r in MATERIALITY_RANK.items() if r >= MATERIALITY_RANK[min_materiality]]
    tickers = ", ".join("?" for _ in watchlist)

    changes = con.execute(
        f"""
        SELECT c.ticker, t.filed_at, t.change_type, t.category, t.materiality, t.summary,
               t.evidence_new, t.evidence_verified
        FROM fact_text_change t JOIN dim_company c USING (cik)
        WHERE c.ticker IN ({tickers}) AND t.filed_at >= ?
          AND t.materiality IN ({", ".join("?" for _ in allowed)})
        ORDER BY t.filed_at DESC, c.ticker
        """,
        [*watchlist, since, *allowed],
    ).fetchall()
    alerts = con.execute(
        f"""
        SELECT ticker, alert_type, severity, anchor_date FROM fact_alerts
        WHERE ticker IN ({tickers}) AND anchor_date >= ? ORDER BY anchor_date DESC
        """,
        [*watchlist, since],
    ).fetchall()
    events = con.execute(
        f"""
        SELECT c.ticker, e.filed_at, e.event_type, e.item_code
        FROM fact_events e JOIN dim_company c USING (cik)
        WHERE c.ticker IN ({tickers}) AND e.filed_at >= ? AND e.severity = 'high'
        ORDER BY e.filed_at DESC
        """,
        [*watchlist, since],
    ).fetchall()

    lines = [
        f"# SEC change digest since {since.isoformat()}",
        "",
        f"Watchlist: {', '.join(watchlist)}",
        "",
    ]
    lines.append(f"## Alerts ({len(alerts)})")
    lines += [f"- **{t}** {a} ({s}), {d}" for t, a, s, d in alerts] or ["- none"]
    lines += ["", f"## Material risk-factor changes ({len(changes)})"]
    for ticker, filed, ctype, cat, mat, summary, evidence, verified in changes:
        lines.append(f"- **{ticker}** {filed} · {ctype} · {cat} · {mat}: {summary}")
        if evidence:
            flag = "" if verified else " _(quote not verified)_"
            lines.append(f"  > {evidence[:300]}{flag}")
    if not changes:
        lines.append("- none")
    lines += ["", f"## High-severity 8-K events ({len(events)})"]
    lines += [f"- **{t}** {d} · {ev} (item {item})" for t, d, ev, item in events] or ["- none"]
    return "\n".join(lines) + "\n"


def write_digest(text: str, folder: Path, day: date) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day.isoformat()}.md"
    path.write_text(text, encoding="utf-8")
    return path


def send_to_slack(text: str, webhook_url: str) -> None:
    response = httpx.post(webhook_url, json={"text": text[:39000]}, timeout=15)
    response.raise_for_status()
    logger.info("digest_sent_to_slack chars=%d", len(text))


def default_since(today: date, days: int) -> date:
    return today - timedelta(days=days)
