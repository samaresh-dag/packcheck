{#- Raw text -> finite DOUBLE, else NULL. TRY_CAST alone accepts 'nan' and 'inf', which
    would pass the range rules (every comparison with NaN is false) and break Postgres
    numeric. Unparseable text is counted separately in silver_cast_failures. -#}
{% macro to_number(expr) -%}
    case when isfinite(try_cast({{ expr }} as double)) then try_cast({{ expr }} as double) end
{%- endmacro %}
