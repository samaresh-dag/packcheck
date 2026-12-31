{#- normalize_tag + tag_list: one spelling per OFF tag. OFF leaves tags it doesn't recognise as typed
    ('en:Whey protein', 'en:Namkeen'); normalising both the data (Silver) and the seed
    (tested) recovers ~83 India tag matches the raw strings miss. -#}
{% macro normalize_tag(expr) -%}
    lower(regexp_replace(trim({{ expr }}), '\s+', '-', 'g'))
{%- endmacro %}

{#- OFF comma-joined tag string -> normalised, de-duplicated, SORTED list ([] when empty).
    Sorted because list_distinct's order isn't guaranteed, and row_hash must be stable. -#}
{% macro tag_list(column) -%}
    list_sort(list_distinct(list_filter(
        list_transform(string_split(coalesce({{ column }}, ''), ','), lambda t: {{ normalize_tag('t') }}),
        lambda t: t <> ''
    )))
{%- endmacro %}
