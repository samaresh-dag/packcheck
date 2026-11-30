{#- Use the configured schema name as-is ("silver", "gold", "ref"),
    instead of dbt's default "<target_schema>_<custom>" prefixing. -#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ (custom_schema_name or target.schema) | trim }}
{%- endmacro %}
