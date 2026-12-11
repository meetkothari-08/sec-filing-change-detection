select
    change_id,
    category,
    materiality,
    summary,
    evidence_old,
    evidence_new,
    evidence_verified,
    prompt_version,
    model as llm_model
from {{ source('pipeline', 'silver_change_labels') }}
