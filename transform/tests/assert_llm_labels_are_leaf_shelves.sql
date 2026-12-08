-- An LLM label must name a final shelf: never a family that refine rules still have to split
-- (Biscuits & Cookies), so an LLM pick can't leave a product on an unpublished shelf (M7c).
select l.code, l.category
from {{ ref('llm_category_labels') }} as l
inner join {{ ref('categories') }} as c on l.category = c.category
where c.is_family
