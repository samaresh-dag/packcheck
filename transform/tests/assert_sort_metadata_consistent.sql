-- Shelf sort metadata (DESIGN §7):
--   * every ranked shelf opens on lowest calories first (user call, 10 Dec 2026): one default
--     everywhere, so shelves read the same way; users can still switch to any sort
--   * sugar and sodium floors still guard those sorts when a user picks them
--   * an exemption needs a floor; a fat or protein cap needs its target shelf (and vice versa)
select category, 'default_sort must be kcal_asc' as problem
from {{ ref('categories') }}
where default_sort is distinct from 'kcal_asc' and category <> 'Other'
union all
select category, 'Other is never ranked, so it has no default_sort'
from {{ ref('categories') }}
where default_sort is not null and category = 'Other'
union all
select category, 'sugar_floor_exempt_pattern without a floor or a sugar share'
from {{ ref('categories') }}
where sugar_floor_exempt_pattern is not null and min_sugars_100g is null and min_sugar_share_of_carbs is null

union all
select category, 'sodium_floor_exempt_pattern without a floor'
from {{ ref('categories') }}
where sodium_floor_exempt_pattern is not null and min_sodium_mg_100g is null
union all
select category, 'max_fat_100g and fat_cap_category must be set together'
from {{ ref('categories') }}
where (max_fat_100g is null) <> (fat_cap_category is null)
union all
select category, 'max_protein_100g and protein_cap_category must be set together'
from {{ ref('categories') }}
where (max_protein_100g is null) <> (protein_cap_category is null)
