# 0004: XBRL tag normalization and restatements

**Status:** accepted (Week 2/4)

## Problem
Company facts list every value under its us-gaap tag, repeated in every filing that
reports it (comparatives), sometimes with different values (restatements), and companies
switch tags over time (e.g. `SalesRevenueNet` -> `RevenueFromContractWithCustomer...`).

## Options
1. Use the `frames` API (one value per tag and period across companies): still leaves
   tag variety unsolved.
2. **Map tags to canonical metrics with a priority order and pick one value per period.**

## Choice
- `config/xbrl_tag_map.csv` (metric, tag, priority, unit, kind) as data, not code.
- Keep only annual values from 10-K/10-K/A with `fp == FY`. Flow metrics must span 350-380
  days; balance-sheet metrics must be instants.
- **Fiscal year from the period end date, not the `fy` field.** `fy` describes the filing
  a value came from, so a 2024 10-K's comparative 2022 revenue has `fy = 2024`.
- Per (company, metric, period end): the highest-priority tag with data wins; within it
  the latest `filed` value wins (restatement); `restated = true` if values differed.
- YoY, ratios and anomaly z-scores are computed in dbt (`fact_financials`). z-scores are
  computed against the company's own earlier years (window ends at the previous year, so
  a year is never compared with itself) and against sector peers in the same year.

## Result
- Unit tests: priority order, restatement handling, comparative duplicates, the `fy` trap,
  duration filter.
- Simplifications to revisit: `total_debt` uses long-term debt tags only; banks have no
  gross profit or inventory, so those ratios are simply absent for them.
- Accuracy vs reported statements is measured by spot checks
  (`eval/labels/financial_spot_checks.csv`). **Not measured yet.**
