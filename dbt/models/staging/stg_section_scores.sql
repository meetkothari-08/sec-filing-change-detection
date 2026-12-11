select
    accession,
    prior_accession,
    section,
    similarity,
    pct_changed,
    n_unchanged,
    n_modified,
    n_added,
    n_removed
from {{ source('pipeline', 'silver_section_scores') }}
