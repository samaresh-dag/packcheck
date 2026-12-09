{#
  Two label values count as the same when they differ only by rounding: within 1% of the larger,
  or 0.05 absolute for small values. A per-serving label converted to per 100 g gives 377.14 kcal
  and 85.71 g protein where another barcode of the same tub says 377 and 85.7 (user report:
  AS-IT-IS Soy Protein Isolate ranked three times). A NULL on either side is no conflict.
#}
{% macro same_value(a, b) -%}
({{ a }} is null or {{ b }} is null
    or abs({{ a }} - {{ b }}) <= greatest(0.05, 0.01 * greatest(abs({{ a }}), abs({{ b }}))))
{%- endmacro %}
