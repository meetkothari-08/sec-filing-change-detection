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

## Revised after the first full run (30 companies)
The two-company run looked fine. With 30 companies, the dbt `unique` test failed on 21 rows
and some ratios were impossible (Capital One's net margin was 175%).

- **Several dates in one year.** Filings also carry mid-year balances and opening balances
  dated a day after year end, when a new accounting rule starts. Only the value at the
  fiscal year end is kept.
- **Bank revenue.** `RevenueFromContractWithCustomer...` covers only customer fees at a
  bank. Revenue is now the total the bank tags itself, or net interest income + noninterest
  income when it tags none. `Revenues` now
  also outranks the contract tag for everyone, because it is the total.
- **Tag switches are not growth.** AMD's debt "grew" 2,466x because the value moved from one
  debt tag to another. YoY is now empty in a year where the source tag changed. The cost is
  a missing data point, for example when companies adopted the 2018 revenue rules.

## Result
- Unit tests: priority order, restatement handling, comparative duplicates, the `fy` trap,
  duration filter.
- Simplifications to revisit: `total_debt` uses long-term debt tags only; banks have no
  gross profit or inventory, so those ratios are simply absent for them.
- Accuracy vs reported statements is measured by spot checks
  (`eval/labels/financial_spot_checks.csv`, none yet) and automatically against the
  numbers printed in the filings (decision 0008).
