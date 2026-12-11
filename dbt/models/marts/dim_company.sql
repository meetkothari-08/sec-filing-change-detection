select
    cik,
    ticker,
    name,
    sector,
    industry
from {{ ref('stg_companies') }}
