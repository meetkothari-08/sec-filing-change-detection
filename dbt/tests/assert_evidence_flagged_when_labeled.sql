-- Every LLM-labeled change must carry an evidence check result.
select change_id
from {{ ref('fact_text_change') }}
where materiality is not null and evidence_verified is null
