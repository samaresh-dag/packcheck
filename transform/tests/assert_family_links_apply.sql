-- every reviewed family link (seed family_links) whose barcodes are both still in Gold must take
-- effect: one family. A link that stops applying (say one barcode moved to another shelf) fails
-- loudly instead of silently showing the duplicate again. A barcode gone from OFF is no
-- failure: the duplicate is gone with it. One edit on OFF can move one barcode to another shelf,
-- so 1-3 broken links only warn; more than 3 means one of our rules broke, and the load is blocked.
{{ config(severity='error', warn_if='>0', error_if='>3') }}

select l.code, l.same_as
from {{ ref('family_links') }} as l
inner join {{ ref('gold_product_families') }} as a on l.code = a.code
inner join {{ ref('gold_product_families') }} as b on l.same_as = b.code
where a.family_id <> b.family_id
