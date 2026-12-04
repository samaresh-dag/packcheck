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
                       check (category_source in ('off_tag', 'name_rule', 'none')),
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
