{#
  True when the protein, carbs and fat on a label hold clearly more energy than its stated kcal:
  Storia juice says 4 kcal with 12.2 g carbs, but those carbs alone are 49 kcal. One of the numbers
  is wrong and we can't tell which. 4 / 4 / 9 kcal per g, minus fibre (some labels count it in the
  carbs, and it holds little energy). A missing macro counts as 0, so the left side is a lower
  bound. Slack: 25% + 15 kcal.
  Exempt: sugar alcohols, which are carbs with roughly half of sugar's energy or less. Sugar-free
  jam, gum and hard candy name them in the ingredients (INS 420 = sorbitol, 953 = isomalt, ...).
#}
{% macro macros_exceed_energy(p) -%}
coalesce(
    round(4 * coalesce({{ p }}.protein_100g, 0)
          + 4 * greatest(coalesce({{ p }}.carbs_100g, 0) - coalesce({{ p }}.fiber_100g, 0), 0)
          + 9 * coalesce({{ p }}.fat_100g, 0), 6) > round(1.25 * {{ p }}.kcal_100g + 15, 6)
    and not regexp_matches(
        lower({{ p }}.name || ' ' || coalesce({{ p }}.ingredients_text, '')),
        'polyol|sugar alcohol|maltitol|sorbitol|xylitol|erythritol|isomalt|mannitol|lactitol|allulose|polydextrose|\b(ins|e)[ -]?(420|421|953|965|966|967|968|1200)\b'
    ),
    false
)
{%- endmacro %}
