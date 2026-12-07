-- M7c shelf split (category_refine_rules):
--   * no product ends on a family: families are intermediate, never published
--   * every family has a catch-all refine rule ('^': matches every name, even an empty one), so the line above holds for new products
--   * a refine rule never targets a family (it would leave the product on an unpublished shelf)
--   * the old "every category has a tag" rule is relaxed for shelves only refine rules reach
select code as item, 'product left on family ' || g.category as problem
from {{ ref('gold_product_categories') }} as g
inner join {{ ref('categories') }} as c using (category)
where c.is_family
union all
select c.category, 'family without a catch-all refine rule'
from {{ ref('categories') }} as c
where c.is_family
    and not exists (
        select 1 from {{ ref('category_refine_rules') }} as r
        where r.from_category = c.category and r.pattern = '^'
    )
union all
select r.rule_id, 'refine rule targets a family'
from {{ ref('category_refine_rules') }} as r
inner join {{ ref('categories') }} as c on r.to_category = c.category
where c.is_family
