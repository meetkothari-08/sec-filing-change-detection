-- One row per company / fiscal year / metric with YoY change and anomaly flags.
-- 10-K only (MVP), so qoq_pct is always null; it is kept for the 10-Q extension.
with metrics as (
    select m.*, c.sector
    from {{ ref('int_financial_metrics') }} as m
    join {{ ref('dim_company') }} as c using (cik)
),

with_prior as (
    select
        *,
        lag(value) over w as prior_value,
        lag(fiscal_year) over w as prior_year,
        lag(source_tag) over w as prior_tag
    from metrics
    window w as (partition by cik, metric order by fiscal_year)
),

with_yoy as (
    select
        *,
        -- No YoY when the company switched tags: the two values may be defined differently.
        -- inventory_minus_revenue_growth is already a change, so it gets no YoY either.
        case
            when prior_year = fiscal_year - 1
                and prior_value <> 0
                and prior_tag = source_tag
                and metric <> 'inventory_minus_revenue_growth'
                then (value - prior_value) / abs(prior_value)
        end as yoy_pct
    from with_prior
),

with_stats as (
    select
        *,
        -- own history: earlier years only, so a year is never compared with itself
        avg(yoy_pct) over own as own_mean,
        stddev_samp(yoy_pct) over own as own_std,
        count(yoy_pct) over own as own_n,
        -- sector peers in the same year
        avg(yoy_pct) over peers as sector_mean,
        stddev_samp(yoy_pct) over peers as sector_std,
        count(yoy_pct) over peers as sector_n
    from with_yoy
    window
        own as (
            partition by cik, metric order by fiscal_year
            rows between unbounded preceding and 1 preceding
        ),
        peers as (partition by sector, metric, fiscal_year)
),

scored as (
    select
        *,
        case
            when own_n >= {{ var('min_history_points') }}
                then (yoy_pct - own_mean) / nullif(own_std, 0)
        end as z_own,
        case
            when sector_n >= {{ var('min_sector_peers') }}
                then (yoy_pct - sector_mean) / nullif(sector_std, 0)
        end as z_sector
    from with_stats
)

select
    cik || '-' || fiscal_year || '-' || metric as financial_id,
    cik,
    fiscal_year,
    'FY' as fiscal_period,
    metric,
    source_tag,
    is_derived,
    value,
    prior_value,
    yoy_pct,
    cast(null as double) as qoq_pct,
    z_own,
    z_sector,
    coalesce(abs(z_own) > {{ var('anomaly_z') }}, false)
        or coalesce(abs(z_sector) > {{ var('anomaly_z') }}, false) as anomaly_flag
from scored
