-- PackCheck serving schema (Supabase Postgres). Source of truth after M1; DESIGN.md §8 mirrors it.
-- Idempotent: safe to apply any number of times (tested in tests/test_schema.py).
-- Requires the Supabase roles `anon` and `authenticated` (they exist on every Supabase project;
-- tests create them on vanilla Postgres via tests/sql/supabase_roles.sql).

create extension if not exists pg_trgm;

-- ---------------------------------------------------------------------------
-- products: one row per barcode, the only table the web app reads for products
-- ---------------------------------------------------------------------------
create table if not exists public.products (
  code                 text primary key,              -- normalised barcode (digits only)
  name                 text not null,
  brand                text,
  aisle                text not null,
  category             text not null,
  is_liquid            boolean not null default false,
  category_source      text not null default 'none'
                       -- manual = a reviewed per-barcode fix (transform/seeds/category_overrides.csv)
                       check (category_source in ('off_tag', 'name_rule', 'manual', 'none')),
  countries            text[] not null default '{}',  -- OFF countries_tags; scope is config-driven

  -- Core macros per 100 g (per 100 ml when is_liquid). Plain numeric on purpose:
  -- a precision overflow on one bad row would otherwise fail the whole batch.
  kcal_100g            numeric,
  protein_100g         numeric,
  carbs_100g           numeric,
  fat_100g             numeric,
  fiber_100g           numeric,                       -- optional: NULL never makes a row 'unverified'

  -- Red-flag inputs
  sugars_100g          numeric,
  sodium_mg_100g       numeric,
  sat_fat_100g         numeric,
  trans_fat_100g       numeric,
  additives_n          smallint,
  nova_group           smallint check (nova_group between 1 and 4),

  -- Flags (DESIGN §6.3, §6.4)
  red_flags            text[] not null default '{}',
  unknown_flags        text[] not null default '{}',
  good_flags           text[] not null default '{}',
  dq_warnings          text[] not null default '{}',

  -- Serving & metadata
  serving_size         text,
  serving_quantity_g   numeric,
  image_url            text,
  ingredients_text     text,
  is_incomplete        boolean not null default false,
  data_source          text not null default 'openfoodfacts',
  source_modified_at   timestamptz,                   -- OFF last_modified_t
  row_hash             text not null,                 -- hash of business columns: change detection / SCD2
  family_id            text,                          -- pack sizes of one product share it (smallest barcode)
  family_size          smallint not null default 1,
  is_family_rep        boolean not null default true, -- the one member leaderboards rank
  first_seen_at        timestamptz not null default now(),
  last_seen_at         timestamptz not null default now(),
  is_active            boolean not null default true, -- false = gone from source (soft delete)
  updated_at           timestamptz not null default now(),

  search_vector tsvector generated always as (
    to_tsvector('english', coalesce(name, '') || ' ' || coalesce(brand, ''))
  ) stored
);

create index if not exists idx_products_leaderboard
  on public.products (category, protein_100g desc)
  where is_incomplete = false and is_active;
create index if not exists idx_products_search    on public.products using gin (search_vector);
create index if not exists idx_products_name_trgm on public.products using gin (name gin_trgm_ops);
create index if not exists idx_products_red_flags on public.products using gin (red_flags);

-- ---------------------------------------------------------------------------
-- categories: shelf metadata the web app needs for navigation and leaderboards.
-- Published from the dbt seed transform/seeds/categories.csv in the same publish
-- transaction as products (M4: diffed against the seed: retired shelves deleted, changed ones
-- upserted, unchanged ones untouched), so a shelf and its products never disagree. No FK from products.category: soft-deleted
-- products may still name a retired shelf; the audit gate `category_known` checks staging.
-- ---------------------------------------------------------------------------
create table if not exists public.categories (
  category       text primary key,
  aisle          text not null,                    -- navigation only, never ranks anything
  is_liquid      boolean not null,                 -- true => values are per 100 ml
  -- deferred: swapping two shelves' order inside one publish must not trip the check mid-way
  display_order  integer not null unique deferrable initially deferred,
  default_sort   text                              -- first leaderboard sort; NULL = no nutrient
                 check (default_sort in ('protein_desc', 'fibre_desc', 'sugar_asc', 'sodium_asc'))
);

-- Staging: same columns, deliberately NO constraints, indexes or generated expression.
-- Bad rows must LAND here so the audit gates can count and report them (status
-- 'failed_audit'); a PK/NOT NULL here would crash the load instead ('error'), and the
-- GIN indexes would only slow each full reload. (WAP, DESIGN §9.)
create table if not exists public.products_staging (like public.products including defaults);
do $$
declare col text;
begin
  for col in
    select column_name from information_schema.columns
    where table_schema = 'public' and table_name = 'products_staging' and is_nullable = 'NO'
  loop
    execute format('alter table public.products_staging alter column %I drop not null', col);
  end loop;
end
$$;

-- ---------------------------------------------------------------------------
-- Run observability
-- ---------------------------------------------------------------------------
create table if not exists public.etl_runs (
  run_id            uuid primary key,
  started_at        timestamptz not null,
  finished_at       timestamptz,
  status            text not null
                    check (status in ('running', 'published', 'failed_audit', 'error',
                                      'skipped_unchanged')),
  source_snapshot   text,          -- bronze snapshot name
  source_sha256     text,
  source_etag       text,          -- OFF export's ETag; equal to the last published run's => skip
  source_bytes      bigint,        -- downloaded export size
  download_seconds  numeric,       -- revisit trigger for delta loads (DESIGN §12)
  countries         text[] not null default '{}',
  git_sha           text,
  rows_scanned      bigint,
  rows_in_scope     integer,
  rows_rejected     integer,
  rows_incomplete   integer,
  rows_published    integer,       -- rows in the published snapshot (= staging rows)
  rows_inserted     integer,       -- new barcodes this run
  rows_updated      integer,       -- row_hash changed or reactivated; 0 on a same-snapshot re-run
  rows_deactivated  integer,
  duration_s        integer
);
-- M6 product families, for databases created before M6 (staging was created LIKE products then)
alter table public.products add column if not exists family_id text;
alter table public.products add column if not exists family_size smallint not null default 1;
alter table public.products add column if not exists is_family_rep boolean not null default true;
alter table public.products_staging add column if not exists family_id text;
alter table public.products_staging add column if not exists family_size smallint;
alter table public.products_staging add column if not exists is_family_rep boolean;

-- Podium audit: category_source gains 'manual'. Re-create the CHECK only when it lacks the new
-- value (same pattern as etl_runs_status_check below: no daily exclusive lock on products).
do $$
begin
  if not exists (select 1 from pg_constraint
                 where conname = 'products_category_source_check'
                   and pg_get_constraintdef(oid) like '%manual%') then
    alter table public.products drop constraint if exists products_category_source_check;
    alter table public.products add constraint products_category_source_check
      check (category_source in ('off_tag', 'name_rule', 'manual', 'none'));
  end if;
end
$$;
-- M4 columns, for databases created before M4 (create table if not exists won't add them)
alter table public.etl_runs add column if not exists rows_inserted integer;
alter table public.etl_runs add column if not exists rows_updated  integer;
-- M5: skip unchanged exports, measure the download
alter table public.etl_runs add column if not exists source_etag      text;
alter table public.etl_runs add column if not exists source_bytes     bigint;
alter table public.etl_runs add column if not exists download_seconds numeric;
-- Re-create the status CHECK only when it lacks the new value: the schema is applied on every
-- run (M5), and an unconditional drop/add would take an exclusive lock on etl_runs each day.
do $$
begin
  if not exists (select 1 from pg_constraint
                 where conname = 'etl_runs_status_check'
                   and pg_get_constraintdef(oid) like '%skipped_unchanged%') then
    alter table public.etl_runs drop constraint if exists etl_runs_status_check;
    alter table public.etl_runs add constraint etl_runs_status_check
      check (status in ('running', 'published', 'failed_audit', 'error', 'skipped_unchanged'));
  end if;
end
$$;

create table if not exists public.dq_results (
  run_id     uuid not null references public.etl_runs (run_id) on delete cascade,
  check_name text not null,
  status     text not null check (status in ('pass', 'warn', 'fail')),
  observed   numeric,
  threshold  numeric,
  detail     text,
  primary key (run_id, check_name)
);

create table if not exists public.rejected_records (
  run_id  uuid not null references public.etl_runs (run_id) on delete cascade,
  code    text,
  reason  text not null,
  payload jsonb
);
create index if not exists idx_rejected_run on public.rejected_records (run_id);

-- ---------------------------------------------------------------------------
-- Row Level Security: anonymous read on serving tables only.
-- products_staging and rejected_records have RLS on and NO policy => invisible to the web app.
-- ---------------------------------------------------------------------------
alter table public.products          enable row level security;
alter table public.categories        enable row level security;
alter table public.products_staging  enable row level security;
alter table public.etl_runs          enable row level security;
alter table public.dq_results        enable row level security;
alter table public.rejected_records  enable row level security;

drop policy if exists "public read" on public.products;
create policy "public read" on public.products   for select to anon, authenticated using (true);
drop policy if exists "public read" on public.categories;
create policy "public read" on public.categories for select to anon, authenticated using (true);
drop policy if exists "public read" on public.etl_runs;
create policy "public read" on public.etl_runs   for select to anon, authenticated using (true);
drop policy if exists "public read" on public.dq_results;
create policy "public read" on public.dq_results for select to anon, authenticated using (true);

-- RLS filters rows; GRANTs decide whether a role may touch the table at all.
-- Supabase's default privileges GRANT ALL on new tables to anon/authenticated, including
-- TRUNCATE (which bypasses RLS). Start from zero, then grant read on serving tables only.
revoke all on public.products, public.categories, public.products_staging, public.etl_runs,
              public.dq_results, public.rejected_records
  from anon, authenticated;
grant select on public.products, public.categories, public.etl_runs, public.dq_results
  to anon, authenticated;

-- ---------------------------------------------------------------------------
-- Read API for the web app (M6). The browser holds only the anon key, so everything it needs
-- is here: read-only, SECURITY INVOKER (RLS and grants still apply to the caller), stable,
-- with a capped row count. Re-created on every apply, so a change here deploys with the
-- next pipeline run.
-- ---------------------------------------------------------------------------

-- Search by text (full-text + typo-tolerant trigram) or by barcode. DESIGN §11: a scanned
-- or typed barcode may be 8, 12 or 13 digits; OFF stores UPC-A (12) zero-padded to 13, so
-- both forms are tried.
create or replace function public.search_products(q text, max_rows integer default 20)
returns setof public.products
language sql stable security invoker
set search_path = public, extensions, pg_temp
as $$
  with input as (
    select btrim(q) as q, websearch_to_tsquery('english', btrim(q)) as tsq,
           btrim(q) ~ '^[0-9]{8,14}$' as is_code
  )
  select p.*
  from public.products p, input i
  where p.is_active
    and length(i.q) between 2 and 100
    and (
      (i.is_code and p.code in (i.q, '0' || i.q, ltrim(i.q, '0'), lpad(ltrim(i.q, '0'), 13, '0')))
      or (not i.is_code and p.is_family_rep and (p.search_vector @@ i.tsq or p.name % i.q))  -- words: one row per family
    )
  order by
    i.is_code and p.code = i.q desc,        -- exact barcode first
    ts_rank(p.search_vector, i.tsq) desc,   -- then whole-word matches
    similarity(p.name, i.q) desc,           -- then near-spellings ("amool" -> "Amul")
    p.is_incomplete,                        -- complete labels before incomplete ones
    p.code
  limit least(greatest(max_rows, 1), 50);
$$;

-- One shelf, one sort (DESIGN §7 ordering rules), defined ONCE here and used by both
-- leaderboard() and product_rank(), so a product's rank can't disagree with the list it is in.
-- A NULL value, or a value flagged implausible for that nutrient, always sorts after every
-- verified value: unknown is never "best". Incomplete and inactive products are never ranked.
create or replace function public.shelf_ranking(shelf text, sort text)
returns table (code text, rank bigint, ranked bigint)
language plpgsql stable security invoker
set search_path = public, extensions, pg_temp
as $$
begin
  if sort is null or sort not in ('protein_desc', 'fibre_desc', 'sugar_asc', 'sodium_asc') then
    raise exception 'unknown sort %', sort using errcode = '22023';
  end if;
  return query
  select p.code,
         row_number() over (order by
           case sort
             when 'protein_desc' then p.protein_100g is null
             when 'fibre_desc'   then p.fiber_100g is null
             when 'sugar_asc'    then p.sugars_100g is null or 'implausible_low_sugar' = any(p.dq_warnings)
             when 'sodium_asc'   then p.sodium_mg_100g is null or 'implausible_low_sodium' = any(p.dq_warnings)
           end,
           case when sort = 'protein_desc' then p.protein_100g end desc nulls last,
           case when sort = 'fibre_desc'   then p.fiber_100g end desc nulls last,
           case when sort = 'sugar_asc'    then p.sugars_100g end asc nulls last,
           case when sort = 'sodium_asc'   then p.sodium_mg_100g end asc nulls last,
           p.name, p.code),
         count(*) over ()
  from public.products p
  where p.is_active and not p.is_incomplete and p.category = shelf
    and p.is_family_rep; -- one row per product family (pack sizes), M6
end
$$;

-- The leaderboard page: one shelf, ranked, optionally filtered. `strict` hides products with any
-- unknown red-flag input; `exclude_red` hides products with any red flag; `low_fat` keeps only
-- products that meet the EU "low fat" claim: <= 3 g per 100 g, <= 1.5 g per 100 ml for drinks.
-- A missing fat value never passes it (unknown != safe). NULL filters = off. Ranks are the
-- shelf's ranks (r.rank), so a filtered list keeps each product's real place on the shelf.
-- The old 5-argument version is dropped: two overloads would make named-argument RPC calls
-- ambiguous. load.apply_schema sends this file as ONE query, which Postgres runs as one implicit
-- transaction, so the API never sees a moment with no leaderboard().
drop function if exists public.leaderboard(text, text, boolean, boolean, integer);
create or replace function public.leaderboard(
  shelf text, sort text, strict boolean default false, exclude_red boolean default false,
  max_rows integer default 100, low_fat boolean default false
)
returns setof public.products
language sql stable security invoker
set search_path = public, extensions, pg_temp
as $$
  select p.*
  from public.shelf_ranking(shelf, sort) r
  join public.products p on p.code = r.code
  where (not coalesce(strict, false) or cardinality(p.unknown_flags) = 0)
    and (not coalesce(exclude_red, false) or cardinality(p.red_flags) = 0)
    and (not coalesce(low_fat, false)
         or p.fat_100g <= case when p.is_liquid then 1.5 else 3 end)
  order by r.rank
  limit least(greatest(coalesce(max_rows, 100), 1), 200);
$$;

-- A product's place on its shelf under the shelf's default sort, however far down it sits
-- (the leaderboard page shows at most 200). No row: incomplete, inactive, or a shelf with no
-- default sort (Ghee, Other).
create or replace function public.product_rank(product_code text)
returns table (rank bigint, ranked bigint, sort text)
language sql stable security invoker
set search_path = public, extensions, pg_temp
as $$
  select r.rank, r.ranked, c.default_sort
  from public.products p
  join public.products rep          -- any pack size gets its family's rank
    on rep.is_family_rep and rep.is_active
   and (rep.family_id = p.family_id or (p.family_id is null and rep.code = p.code))
  join public.categories c on c.category = p.category and c.default_sort is not null
  cross join lateral public.shelf_ranking(p.category, c.default_sort) r
  where p.code = product_code and r.code = rep.code;
$$;

-- Data Health page: per-shelf coverage of what is live now.
create or replace view public.shelf_health with (security_invoker = true) as
select
  c.category, c.aisle, c.display_order,
  count(p.code)                                              as products,
  count(p.code) filter (where p.is_incomplete)               as incomplete,
  round(100.0 * count(p.code) filter (where p.is_incomplete) / nullif(count(p.code), 0), 1)
                                                             as incomplete_pct,
  count(p.code) filter (where not p.is_incomplete and cardinality(p.unknown_flags) > 0)
                                                             as unverified
from public.categories c
left join public.products p on p.category = c.category and p.is_active
group by c.category, c.aisle, c.display_order;

-- Data Health page: reject COUNTS per run and reason. Deliberately a definer-rights view (the
-- Supabase advisor's `security_definer_view` warning is expected and accepted here; the
-- default): anon may see how many rows were quarantined and why, but never rejected_records
-- itself, whose raw payloads stay private (tested).
create or replace view public.reject_reason_counts as
select run_id, reason, count(*)::integer as rows_rejected
from public.rejected_records
group by run_id, reason;

revoke all on public.shelf_health, public.reject_reason_counts from anon, authenticated;
grant select on public.shelf_health, public.reject_reason_counts to anon, authenticated;
revoke all on function public.search_products(text, integer), public.shelf_ranking(text, text),
                       public.leaderboard(text, text, boolean, boolean, integer, boolean),
                       public.product_rank(text) from public;
grant execute on function public.search_products(text, integer), public.shelf_ranking(text, text),
                          public.leaderboard(text, text, boolean, boolean, integer, boolean),
                          public.product_rank(text)
  to anon, authenticated;
