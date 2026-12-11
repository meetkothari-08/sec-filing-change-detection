select
    cik,
    ticker,
    name,
    sector,
    industry
from {{ source('pipeline', 'silver_companies') }}
where cik is not null  -- companies whose ticker never resolved have no filings to join
