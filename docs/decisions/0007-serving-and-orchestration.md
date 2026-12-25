# 0007: Gold layer, alerts, and orchestration

**Status:** accepted

## Problem
Turn silver tables into something analysts can query and that runs unattended every day.

## Choice
- **dbt for silver -> gold.** Staging views, intermediate pivots/ratios, mart tables in a
  star schema (`dim_company`, `dim_filing`, `fact_*`). dbt tests: unique, not_null,
  relationships, accepted_values, plus two singular tests. Thresholds are passed from
  `config/settings.yaml` with `--vars`.
- **Alerts in Python, rules in YAML.** Window logic over three signal types is clearer in
  ~100 lines of Python than in generated SQL. `fact_alerts` is tested as a dbt source.
  Alert ids are deterministic and creation time is preserved, so filing-to-alert latency
  is measurable.
- **One stage function per step** (`secdelta.stages`), used by both the CLI and Dagster
  assets, so there is one implementation. Each stage opens and closes its own DuckDB
  connection because DuckDB allows a single writer and dbt runs as a subprocess.
- **Dagster** daily schedule at 06:30 New York time; assets mirror the layers.
- **Digest** always written to a file; Slack only with an explicit `--send`.

## Result
- `dbt build` passes on a warehouse built from test fixtures (see tests/test_end_to_end.py).
- The dashboard first kept one connection open, which locked the file and made every
  pipeline write fail while a browser tab was open. It now opens the warehouse for each page
  load and closes it again, and shows a message if the pipeline is writing at that moment.
- Docker Compose runs Dagster and the dashboard against a mounted `data/` volume. CI builds
  the image and loads the Dagster definitions in it.
