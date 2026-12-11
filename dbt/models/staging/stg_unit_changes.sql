select
    change_id,
    accession,
    prior_accession,
    section,
    change_type,
    current_index,
    prior_index,
    similarity,
    fuzzy_ratio,
    current_text,
    prior_text
from {{ source('pipeline', 'silver_unit_changes') }}
