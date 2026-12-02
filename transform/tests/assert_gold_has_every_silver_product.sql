-- Classification must never drop a product (inner joins in Gold would do so silently).
select code from {{ ref('silver_products') }}
except
select code from {{ ref('gold_products') }}
