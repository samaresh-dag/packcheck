-- WARNING, not an error: a product family (gold_product_families) should come from one brand
-- owner. Any two members with a brand should have brands that look alike once spaces,
-- punctuation and accents are ignored (equal, one a prefix of the other, <= 2 edits:
-- "Britania" / "Britannia", or the same first 6 letters: "Kellogg's India" / "Kellogs",
-- "Hindustan Unilever" / "Hindusthan Uniliver", or the first 8 letters within 2 edits). Unlike brands in one family ("Snickers" / "Bounty") can mean a
-- merge hid a different product, so each hit is reviewed by hand. It warns rather than fails
-- because OFF's brand is sometimes the wrong one. Reviewed members (10 Dec 2026) are listed
-- below: Britannia Marie Gold 8901063371019 is branded "Parle" on OFF but carries Britannia's
-- barcode prefix and name; 8901063162365 is "Britania" (vs "Britannia Industries Ltd").
{{ config(severity='warn') }}

with keyed as (
    select
        family_id, code, name, brand,
        regexp_replace(lower(strip_accents(split_part(coalesce(brand, ''), ',', 1))), '[^a-z0-9]', '', 'g')
            as brand_key
    from {{ ref('gold_products') }}
)

select a.family_id, a.code, a.name, a.brand, b.code as other_code, b.name as other_name, b.brand as other_brand
from keyed as a
inner join keyed as b
    on a.family_id = b.family_id and a.brand_key < b.brand_key
where a.brand_key <> ''
    and a.code not in ('8901063371019', '8901063162365')
    -- barcodes in a reviewed manual link (seed family_links) were checked by hand
    and a.code not in (select code from {{ ref('family_links') }} union select same_as from {{ ref('family_links') }})
    and b.code not in (select code from {{ ref('family_links') }} union select same_as from {{ ref('family_links') }})
    and b.code not in ('8901063371019', '8901063162365')
    and not starts_with(b.brand_key, a.brand_key)
    and not starts_with(a.brand_key, b.brand_key)
    and levenshtein(a.brand_key, b.brand_key) > 2
    and not (length(a.brand_key) >= 6 and left(a.brand_key, 6) = left(b.brand_key, 6))
    and levenshtein(left(a.brand_key, 8), left(b.brand_key, 8)) > 2  -- "coco-cola" / "Coca-Cola Company"
