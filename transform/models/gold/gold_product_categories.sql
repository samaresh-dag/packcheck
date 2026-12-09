-- Exactly one category per product (DESIGN §7). Precedence:
--   0. category_overrides seed: a reviewed, per-barcode correction for products whose OFF data
--      is wrong in a way no rule can safely catch (Mountain Dew tagged 'cheeses'). Final: no
--      cap or redirect applies after it. category_source = 'manual'.
--   1. override name rules (applies_to = 'all'): brand/safety knowledge beats OFF tags
--   2. OFF tag map: highest match_priority wins (unique, so no ties)
--   3. fallback name rules (applies_to = 'untagged'): only when no tag matched
--   4. llm_category_labels seed (M7c): an LLM's pick from the leaf shelves, only while the
--      name, brand and ingredients still hash to what it saw (input_md5; the same expression as
--      scripts/llm_shelf_labels.py, tested), so an edited product falls back to 'Other'.
--      category_source = 'llm'
--   5. 'Other' (category_source = 'none')
-- Then, only when the winner is a LIQUID category ("form beats category"):
--   a. a form-redirect tag (it's the powder, not the drink) -> redirect_category
--   b. kcal above the category's cap -> best SOLID name rule, else a SOLID llm label, else
--      'Other', + dq_warning
-- (a before b: the redirect tag says what the product is; the cap only says what it isn't.)
-- Finally, a FAT cap ("form beats category" for solids): fried dal namkeen carries the same OFF
-- tags as raw dal (en:pulses) but has ~30 g fat vs ~1 g, so ranking it against raw lentils
-- breaks apples-to-apples. Above categories.max_fat_100g it moves to fat_cap_category.
-- LAST, the M7c shelf split (category_refine_rules, scoped to one shelf each, see refined below).
-- And a PROTEIN cap on flavour-named shelves: a whey powder called "Cookies & Cream" matches the
-- biscuit rule, but no biscuit has ~70 g protein. Above max_protein_100g -> protein_cap_category.

with products as (
    select code, name_text, brand, ingredients_text, category_tags, kcal_100g, fat_100g, protein_100g
    from {{ ref('silver_products') }}
),

categories as (
    select * from {{ ref('categories') }}
),

rule_hits as (
    select p.code, r.category, r.applies_to, r.rule_priority, c.is_liquid
    from products as p
    inner join {{ ref('category_name_rules') }} as r
        on regexp_matches(p.name_text, r.pattern)
        and (r.exclude_pattern is null or not regexp_matches(p.name_text, r.exclude_pattern))
    inner join categories as c on r.category = c.category
),

override_rule as (
    select code, arg_max(category, rule_priority) as category
    from rule_hits where applies_to = 'all' group by code
),

tag_match as (
    select p.code, arg_max(c.category, c.match_priority) as category
    from products as p, unnest(p.category_tags) as t (tag)
    inner join {{ ref('category_tag_map') }} as m on t.tag = m.off_tag
    inner join categories as c on m.category = c.category
    group by p.code
),

fallback_rule as (
    select code, arg_max(category, rule_priority) as category
    from rule_hits where applies_to = 'untagged' group by code
),

llm_label as (
    select l.code, l.category
    from {{ ref('llm_category_labels') }} as l
    inner join products as s on l.code = s.code
    where l.category <> 'Other'
        and l.input_md5 = md5(s.name_text || '|' || coalesce(s.brand, '') || '|' || coalesce(s.ingredients_text, ''))
),

best_solid_rule as (
    select code, arg_max(category, rule_priority) as category
    from rule_hits where not is_liquid group by code
),

form_redirect as (
    -- min(): deterministic if a product carries two redirect tags
    select p.code, min(f.redirect_category) as category
    from products as p, unnest(p.category_tags) as t (tag)
    inner join {{ ref('category_form_redirects') }} as f on t.tag = f.off_tag
    group by p.code
),

first_pick as (
    select
        p.code,
        p.kcal_100g,
        p.fat_100g,
        p.protein_100g,
        coalesce(o.category, t.category, f.category, l.category, 'Other') as category,
        case
            when o.category is not null then 'name_rule'
            when t.category is not null then 'off_tag'
            when f.category is not null then 'name_rule'
            when l.category is not null then 'llm'
            else 'none'
        end as category_source
    from products as p
    left join override_rule as o on p.code = o.code
    left join tag_match as t on p.code = t.code
    left join fallback_rule as f on p.code = f.code
    left join llm_label as l on p.code = l.code
),

after_liquid as (
select
    fp.code,
    fp.fat_100g,
    fp.protein_100g,
    case
        when c.is_liquid and r.category is not null then r.category
        when c.is_liquid and fp.kcal_100g > c.max_kcal_100g
            then coalesce(s.category, ls.category, 'Other')
        else fp.category
    end as category,
    case
        when c.is_liquid and r.category is not null then 'off_tag'
        when c.is_liquid and fp.kcal_100g > c.max_kcal_100g
            then case
                when s.category is not null then 'name_rule'
                when ls.category is not null then 'llm'
                else 'none'
            end
        else fp.category_source
    end as category_source,
    coalesce(c.is_liquid and r.category is null and fp.kcal_100g > c.max_kcal_100g, false)
        as rerouted_above_liquid_cap
from first_pick as fp
inner join categories as c on fp.category = c.category
left join form_redirect as r on fp.code = r.code
left join best_solid_rule as s on fp.code = s.code
-- a tag or rule's liquid pick failed the kcal cap and no solid rule matches: an LLM label for a SOLID
-- shelf may still place it (Rol-a-Cola is a candy, not a cola). A liquid LLM pick can't, so a
-- 463 kcal "Red Bull" stays on Other.
left join llm_label as ls
    on fp.code = ls.code
    and ls.category in (select category from categories where not is_liquid)
),

after_fat as (
select
    a.code,
    case
        when a.fat_100g > c.max_fat_100g then c.fat_cap_category
        when a.protein_100g > c.max_protein_100g then c.protein_cap_category
        else a.category
    end as category,
    case
        -- the shelf's own cap decided, not a name rule (M6 review): say so
        when a.fat_100g > c.max_fat_100g or a.protein_100g > c.max_protein_100g then 'cap_reroute'
        else a.category_source
    end as category_source,
    a.rerouted_above_liquid_cap,
    coalesce(a.fat_100g > c.max_fat_100g, false) as rerouted_above_fat_cap,
    coalesce(a.protein_100g > c.max_protein_100g, false) as rerouted_above_protein_cap
from after_liquid as a
inner join categories as c on a.category = c.category
),

-- A product with no name goes on no shelf (user report, 10 Dec 2026: "Unnamed product" rows on
-- podiums): nobody can tell what it is from a leaderboard row. It stays searchable by barcode.
-- category_source 'none' = no shelf decided; a reviewed override still wins.
decided as (
select
    f.code,
    coalesce(o.category, case when p.name_text = '' then 'Other' else f.category end) as category,
    case
        when o.category is not null then 'manual'
        when p.name_text = '' then 'none'
        else f.category_source
    end as category_source,
    f.rerouted_above_liquid_cap and o.category is null as rerouted_above_liquid_cap,
    f.rerouted_above_fat_cap and o.category is null as rerouted_above_fat_cap,
    f.rerouted_above_protein_cap and o.category is null as rerouted_above_protein_cap
from after_fat as f
inner join products as p on f.code = p.code
left join {{ ref('category_overrides') }} as o on f.code = o.code
),

-- M7c shelf split: SCOPED name rules move a product from one shelf to a finer one ("cream" ->
-- Cream Biscuits only when it is already on the biscuit family). One pass, last, so every
-- earlier rule, tag, cap and override keeps working on the coarse shelves it was written for.
-- A reviewed override stays final unless it points at a family (which must be split).
refined as (
    select d.code, arg_max(r.to_category, r.rule_priority) as category
    from decided as d
    inner join products as p on d.code = p.code
    inner join categories as c on d.category = c.category
    inner join {{ ref('category_refine_rules') }} as r
        on r.from_category = d.category
        and regexp_matches(p.name_text, r.pattern)
        and (r.exclude_pattern is null or not regexp_matches(p.name_text, r.exclude_pattern))
    where d.category_source <> 'manual' or c.is_family
    group by d.code
)

select
    d.code,
    coalesce(r.category, d.category) as category,
    d.category_source,
    d.rerouted_above_liquid_cap,
    d.rerouted_above_fat_cap,
    d.rerouted_above_protein_cap
from decided as d
left join refined as r on d.code = r.code
