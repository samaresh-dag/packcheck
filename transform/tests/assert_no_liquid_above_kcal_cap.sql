-- QUALITY_BAR M3: 0 products in a liquid category above its physical-plausibility cap.
select g.code, g.category, g.kcal_100g, c.max_kcal_100g
from {{ ref('gold_products') }} as g
inner join {{ ref('categories') }} as c on g.category = c.category
where c.is_liquid and g.kcal_100g > c.max_kcal_100g
