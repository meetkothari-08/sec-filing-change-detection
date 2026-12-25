-- Long format: reported metrics plus derived ratios, one row per cik / year / metric.
with wide as (
    select
        *,
        lag(fiscal_year) over (partition by cik order by fiscal_year) as prev_year,
        lag(revenue) over (partition by cik order by fiscal_year) as prev_revenue,
        lag(inventory) over (partition by cik order by fiscal_year) as prev_inventory,
        lag(revenue_tag) over (partition by cik order by fiscal_year) as prev_revenue_tag,
        lag(inventory_tag) over (partition by cik order by fiscal_year) as prev_inventory_tag
    from {{ ref('int_financials_wide') }}
),

ratios as (
    select
        cik,
        fiscal_year,
        'gross_margin' as metric,
        gross_profit / nullif(revenue, 0) as value,
        gross_profit_tag || ' / ' || revenue_tag as source_tag
    from wide
    union all
    select
        cik,
        fiscal_year,
        'operating_margin' as metric,
        operating_income / nullif(revenue, 0) as value,
        operating_income_tag || ' / ' || revenue_tag as source_tag
    from wide
    union all
    select
        cik,
        fiscal_year,
        'net_margin' as metric,
        net_income / nullif(revenue, 0) as value,
        net_income_tag || ' / ' || revenue_tag as source_tag
    from wide
    union all
    select
        cik,
        fiscal_year,
        'debt_to_equity' as metric,
        total_debt / nullif(stockholders_equity, 0) as value,
        total_debt_tag || ' / ' || stockholders_equity_tag as source_tag
    from wide
    union all
    select
        cik,
        fiscal_year,
        'current_ratio' as metric,
        current_assets / nullif(current_liabilities, 0) as value,
        current_assets_tag || ' / ' || current_liabilities_tag as source_tag
    from wide
    union all
    select
        cik,
        fiscal_year,
        'days_sales_outstanding' as metric,
        accounts_receivable / nullif(revenue, 0) * 365 as value,
        accounts_receivable_tag || ' / ' || revenue_tag as source_tag
    from wide
    union all
    -- Inventory growing faster than sales is a classic warning sign.
    select
        cik,
        fiscal_year,
        'inventory_minus_revenue_growth' as metric,
        inventory / nullif(prev_inventory, 0) - revenue / nullif(prev_revenue, 0) as value,
        inventory_tag || ' / ' || revenue_tag as source_tag
    from wide
    where prev_year = fiscal_year - 1
        and revenue_tag = prev_revenue_tag
        and inventory_tag = prev_inventory_tag
),

reported as (
    select cik, fiscal_year, metric, value, source_tag from {{ ref('stg_xbrl_facts') }}
)

select cik, fiscal_year, metric, value, source_tag, false as is_derived from reported
union all
select cik, fiscal_year, metric, value, source_tag, true as is_derived
from ratios where value is not null
