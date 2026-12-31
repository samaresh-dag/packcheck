-- The publishable table: one row per product, the same columns as Supabase public.products
-- minus what the database manages itself (first_seen_at, last_seen_at, is_active,
-- updated_at, search_vector). M4 loads it into products_staging.
--
-- Red flags are tri-state (DESIGN §6.3): TRUE -> red_flags, input NULL -> unknown_flags,
-- otherwise clean. A missing value is never treated as safe.

with products as (
    select
        s.*,
        g.category,
        g.category_source,
        g.rerouted_above_liquid_cap,
        c.aisle,
        c.is_liquid,
        c.min_sugars_100g,
        c.sugar_floor_exempt_pattern,
        c.min_sugar_share_of_carbs,
        c.min_sodium_mg_100g,
        c.sodium_floor_exempt_pattern,
        c.max_sodium_mg_100g,
        c.min_kcal_100g,
        c.kcal_floor_exempt_pattern
    from {{ ref('silver_products') }} as s
    inner join {{ ref('gold_product_categories') }} as g on s.code = g.code
    inner join {{ ref('categories') }} as c on g.category = c.category
),

-- M7c: a finer type within one shelf, for filtering and search (Protein Powders: Whey, Plant,
-- Casein, Yeast). From the NAME only: ingredient lists mislead (whey powders list "soy
-- lecithin"). No rule hit = NULL, never a guess: an unknown source is not whey.
subtypes as (
    select p.code, arg_max(r.subtype, r.rule_priority) as subtype
    from products as p
    inner join {{ ref('subtype_rules') }} as r
        on r.category = p.category
        and regexp_matches(p.name_text, r.pattern)
        and (r.exclude_pattern is null or not regexp_matches(p.name_text, r.exclude_pattern))
    group by p.code
),

with_family as (
    select p.*, f.family_id, f.family_size, f.is_family_rep, st.subtype
    from products as p
    inner join {{ ref('gold_product_families') }} as f on p.code = f.code
    left join subtypes as st on p.code = st.code
),

thresholds as (
    -- UK FSA front-of-pack "high" per 100 g; drinks use the per-100 ml values (half).
    -- Trans fat and additives use project thresholds (DESIGN §6.3).
    select
        *,
        case when is_liquid then 11.25 else 22.5 end as sugar_high_g,
        case when is_liquid then 300 else 600 end as sodium_high_mg,
        case when is_liquid then 2.5 else 5.0 end as sat_fat_high_g,
        list_contains(analysis_tags, 'en:palm-oil') as has_palm_tag,
        list_contains(analysis_tags, 'en:palm-oil-free') as has_palm_free_tag,
        -- Shelf sanity floor (DESIGN §6.2): honey labelled 0.9 g sugar at 319 kcal is a
        -- data-entry error, not a healthy honey. Below the floor the value is untrusted, so the
        -- sugar flag becomes UNKNOWN and a lowest-sugar sort can't crown the error. Exemptions
        -- are per shelf (categories.sugar_floor_exempt_pattern): a sugar-free claim explains a
        -- low-sugar JAM but never a low-sugar honey; nuts explain a low-sugar dry-fruit MIX.
        -- Soft Drinks can't have a floor (Diet Coke really is 0 g), so they check sugar against
        -- carbs instead (M6 review): in a drink the carbs are the sugar, and regular Coca-Cola
        -- labelled 0 g sugar with 10.6 g carbs tied Diet Coke at the top of "least sugar".
        coalesce(
            (sugars_100g < min_sugars_100g
             or (carbs_100g >= 3 and sugars_100g < min_sugar_share_of_carbs * carbs_100g))
            and not coalesce(regexp_matches(name_text, sugar_floor_exempt_pattern), false),
            false
        ) as sugar_implausible,
        -- Same idea for salt (M6): Wai Wai noodles, Haldiram bhujia and Heinz ketchup labelled
        -- 0 mg sodium would top a lowest-sodium sort. Exempt by name what is genuinely unsalted
        -- (idiyappam, vinegar, unsalted butter); plain makhana's shelf has no floor at all.
        coalesce(
            sodium_mg_100g < min_sodium_mg_100g
            and not coalesce(regexp_matches(name_text, sodium_floor_exempt_pattern), false),
            false
        ) as sodium_too_low,
        -- ...and a CEILING (user report, M6): a unit slip on OFF (50 mg typed as 50 g) turns curd
        -- into 50,000 mg. Above the shelf's ceiling the value is untrusted, never "high sodium".
        coalesce(sodium_mg_100g > max_sodium_mg_100g, false) as sodium_too_high,
        -- Per-serving values typed into OFF's per-100 g fields (user report, M6): ghee at 5 g fat
        -- and 45 kcal "per 100 g". Every value is scaled down by the same factor, so the label is
        -- internally consistent; what gives it away is ENERGY DENSITY below what the shelf can
        -- physically be (categories.min_kcal_100g: ghee 700, chips 300, oats 250 ...). The kcal
        -- figure OR the energy implied by the macros (4 protein + 4 carbs + 9 fat) can trip it:
        -- some labels mix a per-100 g kcal with per-serving fat (macros explain < 60% of the
        -- stated energy: below that it isn't missing fibre). Nothing is rescaled (the
        -- serving size is often wrong too); the label is simply not trusted.
        coalesce(
            (kcal_100g < min_kcal_100g
             or (4 * protein_100g + 4 * carbs_100g + 9 * fat_100g < min_kcal_100g
                 and 4 * protein_100g + 4 * carbs_100g + 9 * fat_100g < 0.6 * kcal_100g))
            and not coalesce(regexp_matches(name_text, kcal_floor_exempt_pattern), false),
            false
        ) as looks_per_serving,
        -- The opposite contradiction: MORE energy in the macros than the label states (a juice at
        -- 4 kcal with 12.2 g carbs was #1 on Juices). See macros/macros_exceed_energy.sql.
        {{ macros_exceed_energy('with_family') }} as macros_exceed_energy
    from with_family
),

-- a value is untrusted when its own sanity check fails OR the label's energy can't be right
untrusted as (
    select
        *,
        looks_per_serving or macros_exceed_energy as energy_untrusted,
        sugar_implausible or energy_untrusted as sugar_untrusted,
        sodium_too_low or sodium_too_high or energy_untrusted as sodium_implausible
    from thresholds
),

flagged as (
    select
        *,
        -- fixed order in every list, so row_hash is stable
        list_filter([
            case when sugars_100g > sugar_high_g and not sugar_untrusted then 'high_sugar' end,
            case when sodium_mg_100g > sodium_high_mg and not sodium_implausible then 'high_sodium' end,
            case when sat_fat_100g > sat_fat_high_g and not energy_untrusted then 'high_sat_fat' end,
            case when nova_group = 4 then 'ultra_processed' end,
            case when has_palm_tag then 'contains_palm_oil' end,
            case when trans_fat_100g > 0.2 and not energy_untrusted then 'contains_trans_fat' end,
            case when additives_n >= 5 and ingredients_text is not null then 'high_additives' end
        ], lambda f: f is not null) as red_flags,
        list_filter([
            case when sugars_100g is null or sugar_untrusted then 'high_sugar' end,
            case when sodium_mg_100g is null or sodium_implausible then 'high_sodium' end,
            case when sat_fat_100g is null or energy_untrusted then 'high_sat_fat' end,
            case when nova_group is null then 'ultra_processed' end,
            -- 'may contain', 'content unknown' and no tag at all are all unknown, never clean
            case when not has_palm_tag and not has_palm_free_tag then 'contains_palm_oil' end,
            case when trans_fat_100g is null or energy_untrusted then 'contains_trans_fat' end,
            -- an additive count without an ingredient list is a count of nothing
            case when additives_n is null or ingredients_text is null then 'high_additives' end
        ], lambda f: f is not null) as unknown_flags,
        -- opt-in rewards (EU claim thresholds); missing fibre gets no badge and no unknown flag
        list_filter([
            case when fiber_100g >= 6 then 'high_fibre' end,
            case when fiber_100g >= 3 and fiber_100g < 6 then 'source_of_fibre' end
        ], lambda f: f is not null) as good_flags,
        list_concat(
            dq_warnings,
            case when rerouted_above_liquid_cap then ['liquid_kcal_above_cap'] else [] end,
            case when sugar_implausible then ['implausible_low_sugar'] else [] end,
            case when sodium_too_low then ['implausible_low_sodium'] else [] end,
            case when sodium_too_high then ['implausible_high_sodium'] else [] end,
            -- the one warning that keeps a label off every leaderboard (sql/schema.sql)
            case when energy_untrusted then ['implausible_energy_density'] else [] end,
            -- ...and why, when the macros are the reason
            case when macros_exceed_energy then ['macros_exceed_energy'] else [] end
        ) as all_dq_warnings
    from untrusted
),

final as (
    select
        code,
        name,
        brand,
        aisle,
        category,
        is_liquid,
        category_source,
        countries,
        kcal_100g,
        protein_100g,
        carbs_100g,
        fat_100g,
        fiber_100g,
        sugars_100g,
        sodium_mg_100g,
        sat_fat_100g,
        trans_fat_100g,
        additives_n,
        nova_group,
        red_flags,
        unknown_flags,
        good_flags,
        all_dq_warnings as dq_warnings,
        serving_size,
        serving_quantity_g,
        image_url,
        ingredients_text,
        -- DESIGN §6.2: searchable, but never ranked and shown as N/A
        (protein_100g is null or kcal_100g is null) as is_incomplete,
        'openfoodfacts' as data_source,
        source_modified_at,
        -- pack sizes of one product share a family; only the representative is ranked (M6)
        family_id,
        family_size,
        is_family_rep,
        -- M7c: protein source etc.; NULL = not known from the name
        subtype
    from flagged
),

-- Fingerprint of what the app shows: M4 rewrites a row (and bumps updated_at) only when this
-- changes. source_modified_at is left out: OFF bumps it on edits that change nothing we
-- publish, which would otherwise rewrite unchanged rows every day. (M7's reformulation
-- tracker will hash nutrition columns only, so a new photo isn't a "new recipe".)
hash_input as (
    select * exclude (source_modified_at) from final
)

select f.*, md5(to_json(h)::varchar) as row_hash
from final as f
inner join hash_input as h on f.code = h.code
