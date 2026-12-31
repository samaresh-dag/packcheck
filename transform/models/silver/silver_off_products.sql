-- One row per Bronze row: renamed, typed, normalised, deduplicated. Decides each row's
-- reject_reason (NULL = keep). silver_products and silver_rejects split this model, so every
-- Bronze row lands in exactly one of them (tested: assert_silver_conserves_rows).

with bronze as (
    select * from {{ source('bronze', 'off_products') }}
),

typed as (
    select
        regexp_replace(b.code, '[^0-9]', '', 'g') as code_digits,
        coalesce(
            nullif(trim(b.product_name), ''), nullif(trim(b.generic_name), ''), 'Unnamed product'
        ) as name,
        nullif(trim(b.brands), '') as brand,
        -- what the name rules read (DESIGN §7); trimmed so a '$' anchor can match
        trim(lower(coalesce(b.product_name, '') || ' ' || coalesce(b.generic_name, ''))) as name_text,
        {{ tag_list('b.categories_tags') }} as category_tags,
        {{ tag_list('b.countries_tags') }} as countries,
        {{ tag_list('b.ingredients_analysis_tags') }} as analysis_tags,
        nullif(trim(b.ingredients_text), '') as ingredients_text,
        case when try_cast(b.additives_n as integer) between 0 and 1000 then try_cast(b.additives_n as integer) end
            as additives_n,  -- Postgres smallint; >1000 additives is a typo, not a product
        try_cast(b.nova_group as integer) as nova_raw,
        nullif(trim(b.serving_size), '') as serving_size,
        {{ to_number('b.serving_quantity') }} as serving_quantity_g,
        nullif(trim(b.image_url), '') as image_url,
        try_cast(b.last_modified_t as bigint) as modified_epoch,
        {{ to_number('b."energy-kcal_100g"') }} as kcal_label,
        {{ to_number('b."energy-kj_100g"') }} as kj_label,
        {{ to_number('b.energy_100g') }} as energy_kj_generic,
        {{ to_number('b.proteins_100g') }} as protein_100g,
        {{ to_number('b.carbohydrates_100g') }} as carbs_100g,
        {{ to_number('b.fat_100g') }} as fat_100g,
        {{ to_number('b.fiber_100g') }} as fiber_100g,
        {{ to_number('b.sugars_100g') }} as sugars_100g,
        {{ to_number('b.sodium_100g') }} as sodium_g_100g,
        {{ to_number('b.salt_100g') }} as salt_100g,
        {{ to_number('b."saturated-fat_100g"') }} as sat_fat_100g,
        {{ to_number('b."trans-fat_100g"') }} as trans_fat_100g,
        to_json(b) as payload  -- the raw Bronze row, kept for rejected_records
    from bronze as b
),

normalised as (
    select
        *,
        nullif(code_digits, '') as code,
        -- DESIGN §6.1: label kcal, else kJ / 4.184 (energy_100g is kJ too)
        coalesce(
            kcal_label, round(kj_label / 4.184, 1), round(energy_kj_generic / 4.184, 1)
        ) as kcal_100g,
        -- DESIGN §6.1: sodium wins when both are present (salt is often OFF-derived)
        round(coalesce(sodium_g_100g * 1000, salt_100g * 400), 3) as sodium_mg_100g,  -- round: 0.35*1000 = 350.00000000000006
        -- Postgres has CHECK (nova_group between 1 and 4); out-of-range becomes unknown + warning
        case when nova_raw between 1 and 4 then nova_raw end as nova_group,
        to_timestamp(modified_epoch) as source_modified_at,
        -- fibre that can't fit next to the protein and fat (e.g. 65 g protein + 63 g fibre, or an
        -- oil with 100 g fat + 21 g fibre). Labels list carbs with or without fibre, so fibre may
        -- legitimately exceed carbs; it may not push the total past 105 g.
        coalesce(round(coalesce(protein_100g, 0) + coalesce(fat_100g, 0) + fiber_100g, 6) > 105, false)
            as fibre_breaks_balance
    from typed
),

ruled as (
    select
        *,
        -- DESIGN §6.2 hard rules, in a fixed precedence (the first one that fails is the reason).
        -- Sodium and salt are grams per 100 g too: M3 review found 127 products above 100 g
        -- (mg typed as g, up to 753 million mg), 90 of them on leaderboards.
        case
            when code is null then 'missing_barcode'
            when kcal_100g < 0 or kcal_100g > 950 then 'kcal_out_of_range'
            when
                least(protein_100g, carbs_100g, fat_100g, fiber_100g, sugars_100g, sat_fat_100g, trans_fat_100g, sodium_g_100g, salt_100g) < 0
                or greatest(protein_100g, carbs_100g, fat_100g, fiber_100g, sugars_100g, sat_fat_100g, trans_fat_100g, sodium_g_100g, salt_100g) > 100
                then 'macro_out_of_range'
            -- mass balance (M6): 100 g of food can't hold more than ~100 g of protein + fat + carbs
            -- (+5 g for rounding). Only the core macros decide: when they fit and the fibre alone
            -- breaks the balance, the fibre is the wrong number, so it becomes unknown below and the
            -- product stays (M6 review: oils with a bogus fibre value were being hidden).
            when round(coalesce(protein_100g, 0) + coalesce(fat_100g, 0) + coalesce(carbs_100g, 0), 6) > 105
                then 'macro_sum_exceeds_100'
            -- +10 absolute slack: 0-kcal tea with 0.1 g protein is fine (CLAUDE.md gotcha)
            -- rounded: in floating point 1.15 * 100 + 10 = 124.99999999999999, so a label exactly
            -- on the boundary (31.25 g protein, 100 kcal) would be rejected
            when round(4 * protein_100g, 6) > round(1.15 * kcal_100g + 10, 6) then 'protein_exceeds_energy'
            -- the same contradiction for fat (M6 review): 9 kcal per gram, so Sprite at 9.8 g fat
            -- and 40 kcal, or corn flakes at 86.9 g fat and 378 kcal, can't both be true
            when round(9 * fat_100g, 6) > round(1.15 * kcal_100g + 10, 6) then 'fat_exceeds_energy'
        end as rule_violation
    from normalised
),

ranked as (
    select
        *,
        -- One row per barcode: prefer a row that passes the rules, then the newest edit.
        -- payload is the final tie-break so the choice never depends on scan order.
        row_number() over (
            partition by code
            order by rule_violation is not null, modified_epoch desc nulls last, payload
        ) as code_rank
    from ruled
)

select
    code,
    name,
    brand,
    name_text,
    category_tags,
    countries,
    analysis_tags,
    kcal_100g,
    protein_100g,
    carbs_100g,
    fat_100g,
    case when fibre_breaks_balance then null else fiber_100g end as fiber_100g,  -- unknown, never kept wrong
    sugars_100g,
    sodium_mg_100g,
    sat_fat_100g,
    trans_fat_100g,
    additives_n,
    nova_group,
    serving_size,
    serving_quantity_g,
    image_url,
    ingredients_text,
    source_modified_at,
    list_filter([
        case when length(code) not in (8, 12, 13, 14) then 'nonstandard_barcode_length' end,
        case when length(code) in (8, 12, 13, 14) and not {{ gtin_check_digit_ok('code') }} then 'bad_check_digit' end,
        case when nova_raw is not null and nova_group is null then 'invalid_nova_group' end,
        case when sugars_100g > carbs_100g + 1 then 'sugars_exceed_carbs' end,
        case when sat_fat_100g > fat_100g + 0.5 then 'sat_fat_exceeds_fat' end,
        -- labels may list carbs excluding fibre, so this is only a warning (DESIGN §6.4)
        case when fiber_100g > carbs_100g + 1 then 'fiber_exceeds_carbs' end,
        case when fibre_breaks_balance then 'fibre_breaks_mass_balance' end
    ], lambda w: w is not null) as dq_warnings,
    case
        when rule_violation = 'missing_barcode' then rule_violation
        when code_rank > 1 then 'duplicate_code'
        else rule_violation
    end as reject_reason,
    payload
from ranked
