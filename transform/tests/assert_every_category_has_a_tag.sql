-- Every category must be reachable from at least one OFF tag, otherwise its
-- leaderboard can only ever be filled by name rules. Returns offending rows.
-- M7c: a shelf that only refine rules reach (Cup Noodles, Mass Gainers: OFF has no such tag)
-- is exempt; so are families, which are never final.
select c.category
from {{ ref('categories') }} c
left join {{ ref('category_tag_map') }} m using (category)
where not c.is_family
    and c.category not in (select to_category from {{ ref('category_refine_rules') }})
group by c.category
having count(m.off_tag) = 0
