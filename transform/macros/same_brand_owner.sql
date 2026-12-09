{#
  Two products come from the same brand owner (gold_product_families, user report "Super You" vs
  "Superyou"). brand_key is the first OFF brand without spaces, punctuation or accents; stem is the
  barcode's first 10 digits (GS1 company prefix). Either:
    1. the same non-empty brand_key, or
    2. the same stem AND brands that look alike: one missing, one a prefix of the other
       ("4700" / "4700bc", "droetker" / "droetkerfunfoods"), or at most 2 edits apart
       ("britania" / "britannia", "cosmic" / "cosmix", "horlics" / "horlicks").
  The stem alone isn't enough: Mars owns Snickers and Bounty under one prefix, and with each
  brand word stripped both "Snickers Miniatures" and "Bounty Miniatures" read "miniatures".
#}
{% macro same_brand_owner(a, b) -%}
(
    ({{ a }}.brand_key <> '' and {{ a }}.brand_key = {{ b }}.brand_key)
    or ({{ a }}.stem = {{ b }}.stem and (
        {{ a }}.brand_key = '' or {{ b }}.brand_key = ''
        or starts_with({{ a }}.brand_key, {{ b }}.brand_key)
        or starts_with({{ b }}.brand_key, {{ a }}.brand_key)
        or levenshtein({{ a }}.brand_key, {{ b }}.brand_key) <= 2
    ))
)
{%- endmacro %}
