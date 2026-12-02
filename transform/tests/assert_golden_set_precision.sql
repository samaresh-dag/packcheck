-- QUALITY_BAR M3: classification precision on the HELD-OUT golden set (DESIGN decision log).
--   precision = of holdout products the classifier puts in a RANKED category (not 'Other'),
--               the share in the category a human labelled; v1 gate >= 85% (target was 90%).
-- Only label_set = 'holdout' counts: 'dev' labels were used to tune the rules.
-- Guards so the gate can't pass by measuring nothing (M3 review):
--   * every holdout product must reach Gold (a dropped product would silently leave the sample)
--   * at least 100 ranked holdout products must be scored
--   * at most 5 holdout products may fall to 'Other' (pushing products to Other would
--     otherwise RAISE precision; all 207 v4 products were drawn from ranked predictions)
-- Runs only when golden products are present (CI fixture, real data); the synthetic pytest
-- warehouse has none.
with holdout as (
    select l.code, l.expected_category, g.category as predicted
    from {{ ref('golden_categories') }} as l
    left join {{ ref('gold_products') }} as g on l.code = g.code
    where l.label_set = 'holdout'
),

stats as (
    select
        count(*) as labelled,
        count(predicted) as in_gold,
        count(*) filter (where predicted <> 'Other') as ranked,
        count(*) filter (where predicted = 'Other') as fell_to_other,
        count(*) filter (where predicted <> 'Other' and predicted = expected_category) as correct
    from holdout
)

select *, round(100.0 * correct / nullif(ranked, 0), 1) as precision_pct
from stats
where in_gold > 0  -- golden products present in this warehouse
    and (in_gold < labelled or ranked < 100 or fell_to_other > 5 or correct < 0.85 * ranked)
