-- regexp_matches raises on an invalid pattern, which fails this test loudly.
-- Also returns rows if a pattern matches the empty string (it would match everything), except a
-- family's deliberate catch-all '^' in category_refine_rules (M7c).
select rule_id
from {{ ref('category_name_rules') }}
where regexp_matches('', pattern)
   or (exclude_pattern is not null and regexp_matches('', exclude_pattern))
union all
select rule_id
from {{ ref('category_refine_rules') }}
where (pattern <> '^' and regexp_matches('', pattern))
   or (exclude_pattern is not null and regexp_matches('', exclude_pattern))
union all
select rule_id
from {{ ref('subtype_rules') }}
where regexp_matches('', pattern)
   or (exclude_pattern is not null and regexp_matches('', exclude_pattern))
