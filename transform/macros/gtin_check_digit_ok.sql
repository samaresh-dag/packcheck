{#- GS1 check digit for GTIN-8/12/13/14: from the right (excluding the check digit), weight
    the digits 3,1,3,1...; the check digit makes the total a multiple of 10. -#}
{% macro gtin_check_digit_ok(code) -%}
    (
        10 - list_sum(list_transform(
            range(1, length({{ code }})),
            lambda i: cast(substr({{ code }}, length({{ code }}) - i, 1) as integer) * (case when i % 2 = 1 then 3 else 1 end)
        )) % 10
    ) % 10 = cast(right({{ code }}, 1) as integer)
{%- endmacro %}
