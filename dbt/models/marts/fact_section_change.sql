select
    s.accession,
    f.cik,
    s.section,
    s.prior_accession,
    f.filed_at,
    s.similarity,
    s.pct_changed,
    s.n_added,
    s.n_removed,
    s.n_modified,
    s.n_unchanged
from {{ ref('stg_section_scores') }} as s
join {{ ref('dim_filing') }} as f using (accession)
