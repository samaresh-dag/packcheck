-- Tags that DESIGN.md §7 promises to separate must be mapped to the expected category.
with expected(off_tag, category) as (
    values
        ('en:milks', 'Milk'),
        ('en:flavoured-milks', 'Flavoured Milk'),
        ('en:paneer', 'Paneer'),
        ('en:protein-shakes', 'Ready-to-Drink Shakes'),
        ('en:chocolate-biscuits', 'Biscuits & Cookies'),
        ('en:milk-powders', 'Milk Powder & Whiteners'),
        ('en:baby-milks', 'Other')
)
select e.off_tag
from expected e
left join {{ ref('category_tag_map') }} m using (off_tag)
where m.category is distinct from e.category
