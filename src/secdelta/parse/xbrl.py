"""Normalize XBRL company facts into one annual value per company, metric and year.

Problems this solves (see docs/decisions/0004):

1. **Tag variety.** The same concept is reported under different us-gaap tags by
   different companies, or by the same company over time (e.g. revenue as `Revenues`,
   `RevenueFromContractWithCustomerExcludingAssessedTax` or `SalesRevenueNet`).
   `config/xbrl_tag_map.csv` maps tags to canonical metrics with a priority order.
2. **Duplicates.** Each 10-K repeats prior years' values as comparatives, so a single
   period appears in several filings.
3. **Restatements.** When a later filing reports a different value for the same period,
   the latest filed value wins, and the row is flagged `restated`.
4. **The `fy` trap.** A fact's `fy`/`fp` fields describe the *filing* it came from, not
   the period the value covers (a 2024 10-K reports 2022 revenue with fy=2024). So the
   fiscal year is derived from the period end date instead.
5. **Bank revenue.** Banks report total revenue as net interest income + noninterest
   income. Their contract-revenue tag covers customer fees only, so it is replaced by
   that sum when the bank does not tag a total itself.
6. **Two dates in one year.** Filings also report mid-year or opening balances (e.g. the
   day after year end, when a new accounting rule starts). Only the year-end value is kept.

Only annual values from 10-K / 10-K/A are kept (MVP is 10-K only). Flow metrics must cover
roughly a year (350-380 days); balance-sheet metrics are point-in-time.
"""

import csv
import logging
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

logger = logging.getLogger(__name__)

ANNUAL_FORMS = {"10-K", "10-K/A"}
TOTAL_REVENUE_TAGS = {"Revenues", "RevenuesNetOfInterestExpense"}
MIN_ANNUAL_DAYS, MAX_ANNUAL_DAYS = 350, 380


class TagMapping(BaseModel):
    metric: str
    tag: str
    priority: int
    unit: str
    kind: Literal["duration", "instant"]


class AnnualFact(BaseModel):
    cik: int
    metric: str
    fiscal_year: int
    period_start: date | None
    period_end: date
    value: float
    unit: str
    tag: str
    accession: str
    form: str
    filed: date
    n_candidates: int
    restated: bool


def load_tag_map(path: Path) -> list[TagMapping]:
    with path.open(newline="", encoding="utf-8") as f:
        return [TagMapping.model_validate(row) for row in csv.DictReader(f)]


def normalize_company_facts(payload: dict[str, Any], tag_map: list[TagMapping]) -> list[AnnualFact]:
    cik = int(payload["cik"])
    us_gaap = payload.get("facts", {}).get("us-gaap", {})
    candidates: dict[tuple[str, date], list[tuple[int, AnnualFact]]] = defaultdict(list)

    for mapping in tag_map:
        observations = us_gaap.get(mapping.tag, {}).get("units", {}).get(mapping.unit, [])
        for obs in observations:
            fact = _to_annual_fact(cik, mapping, obs)
            if fact is not None:
                candidates[(mapping.metric, fact.period_end)].append((mapping.priority, fact))

    facts = _one_per_year([_pick(options) for options in candidates.values()])
    facts = _use_bank_revenue(facts)
    facts.sort(key=lambda f: (f.metric, f.period_end))
    logger.info("xbrl_normalized cik=%d facts=%d", cik, len(facts))
    return facts


def _one_per_year(facts: list[AnnualFact]) -> list[AnnualFact]:
    """Keep the year-end value when a metric has several dates in the same year.

    Income and cash flow periods show when the fiscal year ends. Without a match, the
    latest date in the year is used.
    """
    year_ends = {f.period_end for f in facts if f.period_start is not None}
    best: dict[tuple[str, int], AnnualFact] = {}
    for f in facts:
        key = (f.metric, f.fiscal_year)
        rank = (f.period_end in year_ends, f.period_end)
        if key not in best or rank > (best[key].period_end in year_ends, best[key].period_end):
            best[key] = f
    return list(best.values())


def _use_bank_revenue(facts: list[AnnualFact]) -> list[AnnualFact]:
    by_key = {(f.metric, f.fiscal_year): f for f in facts}
    for (metric, year), interest in list(by_key.items()):
        if metric != "net_interest_income":
            continue
        other = by_key.get(("noninterest_income", year))
        if other is None or other.period_end != interest.period_end:
            continue
        reported = by_key.get(("revenue", year))
        if reported is not None and reported.tag in TOTAL_REVENUE_TAGS:
            continue
        by_key[("revenue", year)] = interest.model_copy(
            update={
                "metric": "revenue",
                "value": interest.value + other.value,
                "tag": f"{interest.tag}+{other.tag}",
                "restated": interest.restated or other.restated,
            }
        )
    return list(by_key.values())


def _to_annual_fact(cik: int, mapping: TagMapping, obs: dict[str, Any]) -> AnnualFact | None:
    if obs.get("form") not in ANNUAL_FORMS or obs.get("fp") != "FY":
        return None
    end = date.fromisoformat(obs["end"])
    start = date.fromisoformat(obs["start"]) if obs.get("start") else None
    if mapping.kind == "duration":
        if start is None or not MIN_ANNUAL_DAYS <= (end - start).days <= MAX_ANNUAL_DAYS:
            return None
    elif start is not None:
        return None
    return AnnualFact(
        cik=cik,
        metric=mapping.metric,
        fiscal_year=end.year,
        period_start=start,
        period_end=end,
        value=float(obs["val"]),
        unit=mapping.unit,
        tag=mapping.tag,
        accession=obs["accn"],
        form=obs["form"],
        filed=date.fromisoformat(obs["filed"]),
        n_candidates=0,
        restated=False,
    )


def _pick(options: list[tuple[int, AnnualFact]]) -> AnnualFact:
    """Best priority tag first; within that tag, the latest filed value (restatement wins)."""
    best_priority = min(p for p, _ in options)
    same_tag = [f for p, f in options if p == best_priority]
    chosen = max(same_tag, key=lambda f: (f.filed, f.accession))
    restated = len({f.value for f in same_tag}) > 1
    return chosen.model_copy(update={"n_candidates": len(options), "restated": restated})
