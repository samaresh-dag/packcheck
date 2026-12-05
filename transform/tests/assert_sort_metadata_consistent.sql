-- Shelf sort metadata (DESIGN §7):
--   * every ranked shelf has a default sort, except Ghee (no nutrient separates its products)
--   * a sugar sanity floor (or sugar share) only makes sense on a shelf sorted by lowest sugar first
--   * an exemption needs a floor; a fat or protein cap needs its target shelf (and vice versa)
select category, 'missing default_sort' as problem
from {{ ref('categories') }}
where default_sort is null and category not in ('Ghee', 'Other')
union all
select category, 'min_sugars_100g on a shelf not sorted by sugar'
from {{ ref('categories') }}
where min_sugars_100g is not null and default_sort is distinct from 'sugar_asc'
union all
select category, 'min_sugar_share_of_carbs on a shelf not sorted by sugar'
from {{ ref('categories') }}
where min_sugar_share_of_carbs is not null and default_sort is distinct from 'sugar_asc'
union all
select category, 'sugar_floor_exempt_pattern without a floor or a sugar share'
from {{ ref('categories') }}
where sugar_floor_exempt_pattern is not null and min_sugars_100g is null and min_sugar_share_of_carbs is null
union all
select category, 'min_sodium_mg_100g on a shelf not sorted by sodium'
from {{ ref('categories') }}
where min_sodium_mg_100g is not null and default_sort is distinct from 'sodium_asc'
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
