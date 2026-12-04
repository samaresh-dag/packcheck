-- Every row in category_overrides.csv must name a barcode that exists. A typo in a barcode
-- otherwise fails silently: the wrong product stays on the wrong shelf (found in the M6 podium
-- audit). Warn, not fail: a product that later leaves OFF must not break the daily run.
-- Runs on real data only; the CI fixture holds just a handful of the overridden products.
{{ config(severity='warn') }}

select o.code, o.category, o.reason
from {{ ref('category_overrides') }} as o
where o.code not in (select code from {{ ref('silver_products') }})
    and (select count(*) from {{ ref('silver_products') }}) > 10000
