-- The footer's row count must match the rows actually in the file. A mismatch means the
-- snapshot was edited after extract wrote it, so its provenance (and sha256) can't be trusted.
select s.rows_in_scope, b.n
from {{ ref('silver_source_snapshot') }} as s
cross join (select count(*) as n from {{ source('bronze', 'off_products') }}) as b
where s.rows_in_scope is not null and s.rows_in_scope <> b.n
