-- A product family (pack sizes and label versions of one product, M6) must be internally
-- consistent, or a merge would hide a different product behind another one's ranking:
--   * exactly one representative, and family_size = the number of members
--   * every member on the same shelf with the same brand (nutrition may differ only between
--     label versions, which need an identical name: see gold_product_families)
--   * the representative has a complete label whenever any member does, so a family never
--     falls off a leaderboard because an incomplete barcode was picked to stand for it
with fam as (
    select
        family_id,
        count(*) as members,
        count(*) filter (where is_family_rep) as reps,
        max(family_size) as size_max,
        min(family_size) as size_min,
        count(distinct category) as shelves,
        count(distinct lower(trim(split_part(coalesce(brand, ''), ',', 1)))) as brands,
        bool_or(not is_incomplete) as any_complete,
        bool_or(is_family_rep and not is_incomplete) as rep_complete
    from {{ ref('gold_products') }}
    group by family_id
)
select * from fam
where reps <> 1 or size_max <> members or size_min <> members
   or (members > 1 and (shelves <> 1 or brands <> 1))
   or (any_complete and not rep_complete)
