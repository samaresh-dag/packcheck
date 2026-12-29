-- Names every holdout product that is not in Gold, and why: it left the snapshot, or its label is
-- quarantined. Warn, not fail: Open Food Facts edits must not stop the daily run (the precision
-- gate fails once more than 5 are missing). To clear a warning, check the product on OFF, then
-- remove or replace its row in golden_categories.csv.
-- Runs on real data only; on the CI fixture the precision gate allows no missing product at all.
{{ config(severity='warn') }}

select l.code, l.expected_category, coalesce(s.reject_reason, 'not in this snapshot') as why
from {{ ref('golden_categories') }} as l
left join {{ ref('gold_products') }} as g on l.code = g.code
left join {{ ref('silver_off_products') }} as s on l.code = s.code
where l.label_set = 'holdout'
    and g.code is null
    and (select count(*) from {{ ref('silver_products') }}) > 10000
