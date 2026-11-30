-- A form redirect exists to move powders OUT of liquid categories, so its target must be solid.
select r.off_tag
from {{ ref('category_form_redirects') }} r
join {{ ref('categories') }} c on c.category = r.redirect_category
where c.is_liquid
