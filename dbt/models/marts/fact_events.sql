select
    e.accession || '-' || e.item_code as event_id,
    e.accession,
    e.cik,
    e.item_code,
    e.event_type,
    e.severity,
    e.filed_at
from {{ ref('stg_events') }} as e
where e.cik in (select cik from {{ ref('dim_company') }})
