-- Fails (returns rows) if any section change score is out of range.
select *
from {{ ref('fact_section_change') }}
where pct_changed < 0 or pct_changed > 1 or similarity < 0 or similarity > 1.000001
