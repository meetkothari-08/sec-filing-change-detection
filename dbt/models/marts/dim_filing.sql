-- prior_accession = the company's previous original 10-K (amendments excluded).
with originals as (
    select
        *,
        lag(accession) over (partition by cik, form_type order by filed_at) as prior_accession
    from {{ ref('stg_filings') }}
    where not is_amendment
)

select
    f.accession,
    f.cik,
    f.ticker,
    f.form_type,
    f.is_amendment,
    f.period_of_report,
    f.filed_at,
    year(coalesce(f.period_of_report, f.filed_at)) as fiscal_year,
    o.prior_accession
from {{ ref('stg_filings') }} as f
left join originals as o using (accession)
where f.cik in (select cik from {{ ref('dim_company') }})
