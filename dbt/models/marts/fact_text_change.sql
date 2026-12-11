-- One row per changed unit. Label columns are null when the LLM step was disabled
-- (embeddings-only mode) or a unit was skipped by the per-filing cap.
select
    c.change_id,
    c.accession,
    f.cik,
    f.filed_at,
    c.section,
    c.change_type,
    l.category,
    l.materiality,
    l.summary,
    l.evidence_old,
    l.evidence_new,
    l.evidence_verified,
    c.similarity,
    c.fuzzy_ratio,
    l.prompt_version,
    c.current_text,
    c.prior_text
from {{ ref('stg_unit_changes') }} as c
join {{ ref('dim_filing') }} as f using (accession)
left join {{ ref('stg_change_labels') }} as l using (change_id)
where c.change_type <> 'unchanged'
