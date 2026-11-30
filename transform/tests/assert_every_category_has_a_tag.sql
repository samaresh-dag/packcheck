-- Every category must be reachable from at least one OFF tag, otherwise its
-- leaderboard can only ever be filled by name rules. Returns offending rows.
select c.category
from {{ ref('categories') }} c
left join {{ ref('category_tag_map') }} m using (category)
group by c.category
having count(m.off_tag) = 0
