-- Long format: reported metrics plus derived ratios, one row per cik / year / metric.
with wide as (
    select
        *,
        lag(fiscal_year) over (partition by cik order by fiscal_year) as prev_year,
        lag(revenue) over (partition by cik order by fiscal_year) as prev_revenue,
        lag(inventory) over (partition by cik order by fiscal_year) as prev_inventory
    from {{ ref('int_financials_wide') }}
),

ratios as (
    select cik, fiscal_year, 'gross_margin' as metric, gross_profit / nullif(revenue, 0) as value
    from wide
    union all
    select cik, fiscal_year, 'operating_margin', operating_income / nullif(revenue, 0) from wide
    union all
    select cik, fiscal_year, 'net_margin', net_income / nullif(revenue, 0) from wide
    union all
    select cik, fiscal_year, 'debt_to_equity', total_debt / nullif(stockholders_equity, 0) from wide
    union all
    select cik, fiscal_year, 'current_ratio', current_assets / nullif(current_liabilities, 0)
    from wide
    union all
    select cik, fiscal_year, 'days_sales_outstanding', accounts_receivable / nullif(revenue, 0) * 365
    from wide
    union all
    -- Inventory growing faster than sales is a classic warning sign.
    select
        cik,
        fiscal_year,
        'inventory_minus_revenue_growth',
        case
            when prev_year = fiscal_year - 1
                then inventory / nullif(prev_inventory, 0) - revenue / nullif(prev_revenue, 0)
        end
    from wide
),

reported as (
    select cik, fiscal_year, metric, value from {{ ref('stg_xbrl_facts') }}
)

select cik, fiscal_year, metric, value, false as is_derived from reported
union all
select cik, fiscal_year, metric, value, true as is_derived from ratios where value is not null
