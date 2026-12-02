-- Provenance of the Bronze file THIS build read: one row, from the key-value metadata M2 wrote
-- into the Parquet footer. M4 copies it into etl_runs from here instead of guessing which file
-- dbt used, so the run log always names the snapshot the published data actually came from.
-- A file without metadata (hand-made test Bronze) still yields one row, with NULL fields.
with kv as (
    select decode(key) as k, decode(value) as v
    from parquet_kv_metadata('{{ env_var("PACKCHECK_BRONZE_PATH") }}')
)

select
    '{{ env_var("PACKCHECK_BRONZE_PATH") }}' as bronze_path,
    try_cast(max(v) filter (where k = 'snapshot_date') as date) as snapshot_date,
    max(v) filter (where k = 'source_sha256') as source_sha256,
    max(v) filter (where k = 'countries') as countries,
    try_cast(max(v) filter (where k = 'rows_scanned') as bigint) as rows_scanned,
    try_cast(max(v) filter (where k = 'rows_in_scope') as bigint) as rows_in_scope,
    try_cast(max(v) filter (where k = 'bronze_schema_version') as integer) as bronze_schema_version
from kv
