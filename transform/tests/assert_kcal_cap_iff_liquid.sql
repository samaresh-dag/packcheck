-- Every liquid category needs a plausibility cap; solids must not have one
-- (a cap on a solid would silently push real products into 'Other').
select category
from {{ ref('categories') }}
where is_liquid = (max_kcal_100g is null)
