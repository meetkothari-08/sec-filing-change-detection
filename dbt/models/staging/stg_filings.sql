select
    accession,
    cik,
    ticker,
    form as form_type,
    is_amendment,
    filing_date as filed_at,
    report_date as period_of_report
from {{ source('pipeline', 'filing_index') }}
