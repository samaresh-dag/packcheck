-- A product family (pack sizes of one product, M6) must be internally consistent, or a merge
-- would hide a different product behind another one's ranking:
--   * exactly one representative, and family_size = the number of members
--   * every member on the same shelf, with the same brand and the same nutrition per 100 g
with fam as (
    select
        family_id,
        count(*) as members,
        count(*) filter (where is_family_rep) as reps,
        max(family_size) as size_max,
        min(family_size) as size_min,
        count(distinct category) as shelves,
        count(distinct lower(trim(split_part(coalesce(brand, ''), ',', 1)))) as brands,
        count(distinct (protein_100g, kcal_100g, sugars_100g, sodium_mg_100g, fat_100g, carbs_100g, sat_fat_100g)) as recipes
    from {{ ref('gold_products') }}
    group by family_id
)
select * from fam
where reps <> 1 or size_max <> members or size_min <> members
   or (members > 1 and (shelves <> 1 or brands <> 1 or recipes <> 1))
