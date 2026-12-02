-- Per numeric column: non-empty Bronze text that TRY_CAST could not read as a number.
-- Bronze keeps raw text precisely so this can be counted (decision log: "Numeric parsing").
-- M4 turns it into the numeric_cast_failures audit gate (DESIGN §9). One row per column,
-- even when a column is empty, so a missing row can't be mistaken for "0 failures".
with numeric_text as (
    select
        additives_n, nova_group, serving_quantity, last_modified_t,
        "energy-kcal_100g", "energy-kj_100g", energy_100g, proteins_100g,
        carbohydrates_100g, fat_100g, fiber_100g, sugars_100g, sodium_100g, salt_100g,
        "saturated-fat_100g", "trans-fat_100g"
    from {{ source('bronze', 'off_products') }}
),

cells as (
    -- include nulls: every column yields rows, so every column gets a result row
    from numeric_text unpivot include nulls (raw_value for source_column in (columns(*)))
)

select
    source_column,
    count(*) filter (where nullif(trim(raw_value), '') is not null) as non_empty_cells,
    count(*) filter (
        where nullif(trim(raw_value), '') is not null and try_cast(raw_value as double) is null
    ) as failed_casts,
    min(raw_value) filter (
        where nullif(trim(raw_value), '') is not null and try_cast(raw_value as double) is null
    ) as example
from cells
group by source_column
