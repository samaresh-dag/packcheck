{#
  Two products come from the same brand owner (gold_product_families; user reports "Super You" vs
  "Superyou", "As-it-is" vs "AS-IT-IS ONE"). brand_key is the first OFF brand without spaces,
  punctuation or accents; stem / prefix7 are the barcode's first 10 / 7 digits. Either:
    1. the same non-empty brand_key, or
    2. brands that look alike (one a prefix of the other: "asitis" / "asitisone", "4700" /
       "4700bc"; or at most 2 edits apart: "britania" / "britannia") AND the same first 7
       barcode digits (country + GS1 company prefix), or
    3. one brand missing AND the same 10-digit stem (stronger barcode evidence when there's no
       brand at all).
  Never the barcode alone: Mars owns Snickers and Bounty under one prefix, and with each brand
  word stripped both "Snickers Miniatures" and "Bounty Miniatures" read "miniatures".
#}
{% macro same_brand_owner(a, b) -%}
(
    ({{ a }}.brand_key <> '' and {{ a }}.brand_key = {{ b }}.brand_key)
    or ({{ a }}.brand_key <> '' and {{ b }}.brand_key <> '' and {{ a }}.prefix7 = {{ b }}.prefix7 and (
        starts_with({{ a }}.brand_key, {{ b }}.brand_key)
        or starts_with({{ b }}.brand_key, {{ a }}.brand_key)
        or levenshtein({{ a }}.brand_key, {{ b }}.brand_key) <= 2
    ))
    or (({{ a }}.brand_key = '' or {{ b }}.brand_key = '') and {{ a }}.stem = {{ b }}.stem)
)
{%- endmacro %}
