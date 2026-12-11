select
    cik,
    metric,
    fiscal_year,
    period_end,
    value,
    tag as source_tag,
    accession as source_accession,
    restated
from {{ source('pipeline', 'silver_xbrl_facts') }}
