-- QUALITY_BAR M3: classification precision on the HELD-OUT golden set (DESIGN decision log).
--   precision = of holdout products the classifier puts in a RANKED category (not 'Other'),
--               the share in the category a human labelled; v1 gate >= 85% (target was 90%).
-- Only label_set = 'holdout' counts: 'dev' labels were used to tune the rules.
-- Guards so the gate can't pass by measuring nothing (M3 review):
--   * every holdout product must reach Gold (a dropped product would silently leave the sample).
--     On the frozen CI fixture that means all of them. On a real snapshot up to 5 may be missing:
--     Open Food Facts volunteers delete products and break labels, and one such edit must not stop
--     the daily publish. assert_golden_holdout_present names the missing ones (warn).
--   * at least 100 ranked holdout products must be scored
--   * at most 5 holdout products may fall to 'Other' (pushing products to Other would
--     otherwise RAISE precision; every v5 product was drawn from a ranked prediction)
-- Runs when golden products are present, and always on a real snapshot; the synthetic pytest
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
        count(*) - count(predicted) as missing,
        count(*) filter (where predicted <> 'Other') as ranked,
        count(*) filter (where predicted = 'Other') as fell_to_other,
        count(*) filter (where predicted <> 'Other' and predicted = expected_category) as correct
    from holdout
),

snapshot as (
    select count(*) > 10000 as is_real from {{ ref('silver_products') }}
)

select stats.*, round(100.0 * correct / nullif(ranked, 0), 1) as precision_pct
from stats
cross join snapshot
where (in_gold > 0 or is_real)  -- golden products present in this warehouse
    and (missing > case when is_real then 5 else 0 end or ranked < 100 or fell_to_other > 5 or correct < 0.85 * ranked)
