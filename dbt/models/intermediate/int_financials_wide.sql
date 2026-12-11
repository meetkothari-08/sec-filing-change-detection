-- One row per company and fiscal year, one column per canonical metric.
select
    cik,
    fiscal_year,
    max(case when metric = 'revenue' then value end) as revenue,
    max(case when metric = 'gross_profit' then value end) as gross_profit,
    max(case when metric = 'operating_income' then value end) as operating_income,
    max(case when metric = 'net_income' then value end) as net_income,
    max(case when metric = 'total_debt' then value end) as total_debt,
    max(case when metric = 'stockholders_equity' then value end) as stockholders_equity,
    max(case when metric = 'current_assets' then value end) as current_assets,
    max(case when metric = 'current_liabilities' then value end) as current_liabilities,
    max(case when metric = 'accounts_receivable' then value end) as accounts_receivable,
    max(case when metric = 'inventory' then value end) as inventory
from {{ ref('stg_xbrl_facts') }}
group by cik, fiscal_year
