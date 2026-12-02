-- Quarantine: every Bronze row that is not published, with one enumerated reason and the
-- raw row. M4 loads this into rejected_records; nothing is dropped without a trace (G6).
select code, reject_reason as reason, payload
from {{ ref('silver_off_products') }}
where reject_reason is not null
