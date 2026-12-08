-- A product badged 'llm' must sit on exactly the shelf the LLM picked. If a refine rule, cap or
-- override moved it, the badge would credit the LLM with a shelf it never chose.
select g.code, g.category, l.category as labelled_category
from {{ ref('gold_products') }} as g
inner join {{ ref('llm_category_labels') }} as l on g.code = l.code
where g.category_source = 'llm' and g.category <> l.category
union all
-- and every 'llm' product has a label at all
select g.code, g.category, null
from {{ ref('gold_products') }} as g
left join {{ ref('llm_category_labels') }} as l on g.code = l.code
where g.category_source = 'llm' and l.code is null
