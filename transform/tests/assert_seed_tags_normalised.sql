-- Silver normalises OFF tags; a seed tag in any other spelling could never match.
select off_tag from {{ ref('category_tag_map') }} where off_tag <> {{ normalize_tag('off_tag') }}
union all
select off_tag from {{ ref('category_form_redirects') }} where off_tag <> {{ normalize_tag('off_tag') }}
