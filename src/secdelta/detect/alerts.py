"""Combined alerts: several weak signals for one company close together = one strong alert.

Example rule (config/alert_rules.yaml): a new liquidity risk factor + cash down more
than 40% YoY + an officer change within 120 days -> high-severity `liquidity_stress`.

Signals are read from the gold tables built by dbt (fact_text_change, fact_financials,
fact_events), so this stage runs after `secdelta transform`. Each signal has a date
(the filing date it came from). For every signal, we look back `window_days`; if at
least `min_signals` *different* signal kinds of the rule are present, an alert fires,
anchored on the latest filing in the window. Alert ids are deterministic, so re-runs
replace rather than duplicate, and the original creation time is preserved.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

import duckdb
import yaml
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class SignalSpec(BaseModel):
    type: Literal["text_change", "financial", "event"]
    categories: list[str] | None = None
    change_types: list[str] | None = None
    materiality: list[str] | None = None
    metric: str | None = None
    metrics: list[str] | None = None
    yoy_below: float | None = None
    yoy_above: float | None = None
    anomaly: bool | None = None
    event_types: list[str] | None = None


class AlertRule(BaseModel):
    name: str
    severity: Literal["high", "elevated", "normal"]
    window_days: int
    min_signals: int
    signals: list[SignalSpec]


@dataclass(frozen=True)
class Signal:
    kind: int  # index of the SignalSpec within the rule
    cik: str
    day: date
    accession: str | None
    detail: str


def load_alert_rules(path: Path) -> list[AlertRule]:
    with path.open(encoding="utf-8") as f:
        return [AlertRule.model_validate(r) for r in yaml.safe_load(f)["rules"]]


def _in(column: str, values: list[str] | None, params: list) -> str:
    if not values:
        return ""
    params.extend(values)
    return f" AND {column} IN ({', '.join('?' for _ in values)})"


def fetch_signals(con: duckdb.DuckDBPyConnection, kind: int, spec: SignalSpec) -> list[Signal]:
    params: list = []
    if spec.type == "text_change":
        sql = (
            "SELECT cik, filed_at, accession, category || ': ' || coalesce(summary, change_type) "
            "FROM fact_text_change WHERE materiality IS NOT NULL"
            + _in("category", spec.categories, params)
            + _in("change_type", spec.change_types, params)
            + _in("materiality", spec.materiality, params)
        )
    elif spec.type == "event":
        sql = (
            "SELECT cik, filed_at, accession, event_type || ' (item ' || item_code || ')' "
            "FROM fact_events WHERE 1 = 1" + _in("event_type", spec.event_types, params)
        )
    else:
        metrics = spec.metrics or ([spec.metric] if spec.metric else None)
        sql = (
            "SELECT f.cik, d.filed_at, d.accession, "
            "f.metric || ' ' || coalesce(printf('%+.0f%% YoY', f.yoy_pct * 100), '') "
            "FROM fact_financials f JOIN dim_filing d "
            "ON d.cik = f.cik AND d.fiscal_year = f.fiscal_year AND d.form_type = '10-K' "
            "WHERE 1 = 1" + _in("f.metric", metrics, params)
        )
        if spec.yoy_below is not None:
            sql += " AND f.yoy_pct < ?"
            params.append(spec.yoy_below)
        if spec.yoy_above is not None:
            sql += " AND f.yoy_pct > ?"
            params.append(spec.yoy_above)
        if spec.anomaly is not None:
            sql += " AND f.anomaly_flag = ?"
            params.append(spec.anomaly)
    return [Signal(kind, r[0], r[1], r[2], r[3]) for r in con.execute(sql, params).fetchall()]


def evaluate_rule(rule: AlertRule, signals: list[Signal]) -> list[tuple[Signal, list[Signal]]]:
    """Return (anchor, signals_in_window) for every window that satisfies the rule."""
    fired = []
    by_company: dict[str, list[Signal]] = {}
    for s in signals:
        by_company.setdefault(s.cik, []).append(s)
    for company_signals in by_company.values():
        company_signals.sort(key=lambda s: s.day)
        seen_anchors: set[str | None] = set()
        for anchor in company_signals:
            start = anchor.day - timedelta(days=rule.window_days)
            window = [s for s in company_signals if start <= s.day <= anchor.day]
            if (
                len({s.kind for s in window}) >= rule.min_signals
                and anchor.accession not in seen_anchors
            ):
                seen_anchors.add(anchor.accession)
                fired.append((anchor, window))
    return fired


def run_alerts(
    con: duckdb.DuckDBPyConnection,
    rules: list[AlertRule],
    now: datetime | None = None,
) -> int:
    now = now or datetime.now(UTC)
    existing = dict(con.execute("SELECT alert_id, created_at FROM fact_alerts").fetchall())
    tickers = dict(con.execute("SELECT cik, ticker FROM dim_company").fetchall())
    rows = []
    for rule in rules:
        signals = [s for k, spec in enumerate(rule.signals) for s in fetch_signals(con, k, spec)]
        for anchor, window in evaluate_rule(rule, signals):
            alert_id = hashlib.sha256(
                f"{rule.name}|{anchor.cik}|{anchor.accession}".encode()
            ).hexdigest()[:16]
            payload = {
                "anchor_accession": anchor.accession,
                "signals": [
                    {
                        "kind": rule.signals[s.kind].type,
                        "date": s.day.isoformat(),
                        "accession": s.accession,
                        "detail": s.detail,
                    }
                    for s in window
                ],
            }
            rows.append(
                (
                    alert_id,
                    anchor.cik,
                    tickers.get(anchor.cik),
                    rule.name,
                    rule.severity,
                    json.dumps(payload),
                    anchor.day,
                    existing.get(alert_id, now),
                )
            )
    con.execute("BEGIN TRANSACTION")
    con.execute("DELETE FROM fact_alerts")
    if rows:
        con.executemany("INSERT INTO fact_alerts VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.execute("COMMIT")
    logger.info("alerts_written n=%d", len(rows))
    return len(rows)
