-- Nothing disappears: every Bronze row is either a clean product or a reject with a reason.
with counts as (
    select
        (select count(*) from {{ source('bronze', 'off_products') }}) as bronze_rows,
        (select count(*) from {{ ref('silver_products') }}) as kept,
        (select count(*) from {{ ref('silver_rejects') }}) as rejected
)
select * from counts where bronze_rows <> kept + rejected
