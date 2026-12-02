-- Clean products: passed every hard rule and won the barcode dedupe. One row per code.
select * exclude (reject_reason, payload)
from {{ ref('silver_off_products') }}
where reject_reason is null
