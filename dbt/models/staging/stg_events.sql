select
    e.accession,
    e.cik,
    e.filing_date as filed_at,
    e.item_code,
    coalesce(r.event_type, 'unknown') as event_type,
    coalesce(r.severity, 'normal') as severity
from {{ source('pipeline', 'silver_events') }} as e
left join {{ source('pipeline', 'ref_event_rules') }} as r
    on r.item_code = e.item_code
