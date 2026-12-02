-- is_incomplete is exactly "protein or kcal missing"; missing values stay NULL, never 0.
select code from {{ ref('gold_products') }}
where is_incomplete <> (protein_100g is null or kcal_100g is null)
