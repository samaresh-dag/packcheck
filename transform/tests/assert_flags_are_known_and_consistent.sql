-- Flag lists hold only known names, and a flag is never both red and unknown.
with red_names as (
    select unnest(['high_sugar', 'high_sodium', 'high_sat_fat', 'ultra_processed',
                   'contains_palm_oil', 'contains_trans_fat', 'high_additives']) as flag
),

problems as (
    select code, 'unknown red flag ' || f as problem
    from {{ ref('gold_products') }}, unnest(red_flags) as t (f)
    where f not in (select flag from red_names)
    union all
    select code, 'unknown unknown_flag ' || f
    from {{ ref('gold_products') }}, unnest(unknown_flags) as t (f)
    where f not in (select flag from red_names)
    union all
    select code, 'unknown good flag ' || f
    from {{ ref('gold_products') }}, unnest(good_flags) as t (f)
    where f not in ('high_fibre', 'source_of_fibre')
    union all
    select code, 'unknown dq_warning ' || f
    from {{ ref('gold_products') }}, unnest(dq_warnings) as t (f)
    where f not in ('nonstandard_barcode_length', 'bad_check_digit', 'invalid_nova_group',
                    'sugars_exceed_carbs', 'sat_fat_exceeds_fat', 'fiber_exceeds_carbs',
                    'liquid_kcal_above_cap', 'implausible_low_sugar', 'implausible_low_sodium', 'implausible_high_sodium', 'implausible_energy_density',
                    'fibre_breaks_mass_balance', 'macros_exceed_energy')
    union all
    -- an implausible sugar value is treated as unknown, never as "low sugar" (unknown != safe)
    select code, 'implausible sugar not treated as unknown'
    from {{ ref('gold_products') }}
    where list_contains(dq_warnings, 'implausible_low_sugar')
        and not list_contains(unknown_flags, 'high_sugar')
    union all
    select code, 'implausible sodium not treated as unknown'
    from {{ ref('gold_products') }}
    where (list_contains(dq_warnings, 'implausible_low_sodium') or list_contains(dq_warnings, 'implausible_high_sodium'))
        and not list_contains(unknown_flags, 'high_sodium')
    union all
    -- a per-serving label is untrusted for every nutrient check (unknown != safe)
    select code, 'per-serving label not treated as unknown'
    from {{ ref('gold_products') }}
    where list_contains(dq_warnings, 'implausible_energy_density')
        and not list_has_all(unknown_flags, ['high_sugar', 'high_sodium', 'high_sat_fat', 'contains_trans_fat'])
    union all
    -- macros_exceed_energy is a reason; implausible_energy_density is what stops the ranking
    select code, 'macros_exceed_energy without implausible_energy_density'
    from {{ ref('gold_products') }}
    where list_contains(dq_warnings, 'macros_exceed_energy')
        and not list_contains(dq_warnings, 'implausible_energy_density')
    union all
    select code, 'both red and unknown'
    from {{ ref('gold_products') }}
    where len(list_intersect(red_flags, unknown_flags)) > 0
)

select * from problems
