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
                       check (category_source in ('off_tag', 'name_rule', 'manual', 'cap_reroute', 'llm', 'none')),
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
  subtype              text,                          -- M7c: finer type within a shelf (protein source); NULL = unknown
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
-- search_products also matches a near-spelling of name + brand ("freakin protein oats"); without
-- this index that OR branch scans every row (M6 review). The expression must stay identical to
-- the one in search_products, or the planner can't use it (tested).
create index if not exists idx_products_name_brand_trgm on public.products
  using gin ((name || ' ' || coalesce(brand, '')) gin_trgm_ops);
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
  default_sort   text                              -- first leaderboard sort; NULL = nothing ranked
                 check (default_sort in ('protein_desc', 'fibre_desc', 'sugar_asc', 'sodium_asc',
                                         'fat_asc', 'kcal_asc'))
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
-- M7c: a finer type within one shelf (Protein Powders: Whey, Plant, Casein, Yeast)
alter table public.products add column if not exists subtype text;
alter table public.products_staging add column if not exists subtype text;

-- category_source gained 'manual' (podium audit) and 'cap_reroute' (M6 review: a product the fat
-- or protein cap moved was labelled 'name_rule' though no name rule fired) and 'llm' (M7c: a
-- reviewed LLM label from the llm_category_labels seed). Re-create the CHECK
-- only when it lacks the newest value (same pattern as etl_runs_status_check below: no daily
-- exclusive lock on products).
do $$
begin
  if not exists (select 1 from pg_constraint
                 where conname = 'products_category_source_check'
                   and pg_get_constraintdef(oid) like '%''llm''%') then
    alter table public.products drop constraint if exists products_category_source_check;
    alter table public.products add constraint products_category_source_check
      check (category_source in ('off_tag', 'name_rule', 'manual', 'cap_reroute', 'llm', 'none'));
  end if;
end
$$;
-- default_sort gained 'fat_asc' and 'kcal_asc' (10 Dec 2026, user call: every shelf opens on
-- lowest calories first). Re-create the CHECK only when it lacks the newest value.
do $$
begin
  if not exists (select 1 from pg_constraint
                 where conname = 'categories_default_sort_check'
                   and pg_get_constraintdef(oid) like '%''kcal_asc''%') then
    alter table public.categories drop constraint if exists categories_default_sort_check;
    alter table public.categories add constraint categories_default_sort_check
      check (default_sort in ('protein_desc', 'fibre_desc', 'sugar_asc', 'sodium_asc',
                              'fat_asc', 'kcal_asc'));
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
      -- words: one row per family. Whole words (FTS) or a near-spelling of the name OR of
      -- name + brand: "freakin protein oats" must find brand "Freaking Protein Oats" (user report)
      or (not i.is_code and p.is_family_rep
          and (p.search_vector @@ i.tsq or p.name % i.q
               or (p.name || ' ' || coalesce(p.brand, '')) % i.q))
    )
  order by
    i.is_code and p.code = i.q desc,        -- exact barcode first
    ts_rank(p.search_vector, i.tsq) desc,   -- then whole-word matches
    greatest(similarity(p.name, i.q),       -- then near-spellings ("amool" -> "Amul"),
             similarity(p.name || ' ' || coalesce(p.brand, ''), i.q)) desc,  -- brand included
    p.is_incomplete,                        -- complete labels before incomplete ones
    p.code
  limit least(greatest(max_rows, 1), 50);
$$;

-- Leaderboard sorts (DESIGN §7 ordering rules), defined ONCE here. sort_value() turns one sort
-- key into one number where SMALLER is better (descending sorts are negated), and NULL means
-- "unknown": a missing value, or (when `trusted`) one flagged implausible for that nutrient.
-- Each key sorts by the trusted value, then the raw one, both `asc nulls last`: unknown is never
-- "best", and a doubtful figure still sorts before no figure at all.
create or replace function public.sort_value(p public.products, sort_key text, trusted boolean default true)
returns numeric
language sql immutable
set search_path = public, extensions, pg_temp
as $$
  select case sort_key
    when 'protein_desc' then -p.protein_100g
    when 'fibre_desc'   then -p.fiber_100g
    when 'sugar_asc'    then case when trusted and 'implausible_low_sugar' = any(p.dq_warnings) then null
                                  else p.sugars_100g end
    when 'sodium_asc'   then case when trusted and p.dq_warnings && array['implausible_low_sodium', 'implausible_high_sodium'] then null
                                  else p.sodium_mg_100g end
    when 'fat_asc'      then p.fat_100g
    when 'kcal_asc'     then p.kcal_100g
  end;
$$;

-- One shelf ranked by up to six sort keys in priority order: the 2nd key only breaks ties on
-- the 1st, and so on (user-chosen, M6). Used by leaderboard() and product_rank(), so a product's
-- rank can't disagree with the list it is in. Incomplete and inactive products are never ranked.
-- The single-sort version is dropped first: functions are matched by argument types.
drop function if exists public.leaderboard(text, text, boolean, boolean, integer, boolean);
drop function if exists public.leaderboard(text, text[], boolean, boolean, integer); -- M7c: + sub
drop function if exists public.leaderboard(text, text, boolean, boolean, integer);
drop function if exists public.shelf_ranking(text, text);
create or replace function public.shelf_ranking(shelf text, sorts text[])
returns table (code text, rank bigint, ranked bigint)
language plpgsql stable security invoker
set search_path = public, extensions, pg_temp
as $$
begin
  if sorts is null or cardinality(sorts) not between 1 and 6
     or array_position(sorts, null) is not null
     or not sorts <@ array['protein_desc', 'fibre_desc', 'sugar_asc', 'sodium_asc', 'fat_asc', 'kcal_asc']
     or (select count(distinct s) from unnest(sorts) s) <> cardinality(sorts) then
    raise exception 'unknown or repeated sort %', sorts using errcode = '22023';
  end if;
  return query
  select p.code,
         row_number() over (order by
           -- sorts[i] past the end is NULL: a constant, so it changes nothing
           public.sort_value(p, sorts[1]) asc nulls last, public.sort_value(p, sorts[1], false) asc nulls last,
           public.sort_value(p, sorts[2]) asc nulls last, public.sort_value(p, sorts[2], false) asc nulls last,
           public.sort_value(p, sorts[3]) asc nulls last, public.sort_value(p, sorts[3], false) asc nulls last,
           public.sort_value(p, sorts[4]) asc nulls last, public.sort_value(p, sorts[4], false) asc nulls last,
           public.sort_value(p, sorts[5]) asc nulls last, public.sort_value(p, sorts[5], false) asc nulls last,
           public.sort_value(p, sorts[6]) asc nulls last, public.sort_value(p, sorts[6], false) asc nulls last,
           p.name, p.code),
         count(*) over ()
  from public.products p
  where p.is_active and not p.is_incomplete and p.category = shelf
    and p.is_family_rep -- one row per product family (pack sizes and label versions), M6
    and not 'implausible_energy_density' = any(p.dq_warnings); -- per-serving numbers can't rank (M6)
end
$$;

-- The leaderboard page: one shelf, ranked by `sorts`, optionally filtered. `strict` hides products
-- with any unknown red-flag input; `exclude_red` hides products with any red flag; `sub` keeps one
-- subtype (M7c: "Whey" on Protein Powders; an unknown subtype never matches). NULL filters = off. Rows come in the shelf's order (r.rank), so a filter never reorders anything; the web
-- numbers the filtered list 1..n and says so, while a product page shows its full-shelf rank.
-- load.apply_schema sends this file as ONE query, which Postgres runs as one implicit
-- transaction, so the API never sees a moment with no leaderboard() during the swap above.
create or replace function public.leaderboard(
  shelf text, sorts text[], strict boolean default false, exclude_red boolean default false,
  max_rows integer default 100, sub text default null
)
returns setof public.products
language sql stable security invoker
set search_path = public, extensions, pg_temp
as $$
  select p.*
  from public.shelf_ranking(shelf, sorts) r
  join public.products p on p.code = r.code
  where (not coalesce(strict, false) or cardinality(p.unknown_flags) = 0)
    and (not coalesce(exclude_red, false) or cardinality(p.red_flags) = 0)
    and (sub is null or p.subtype = sub)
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
  cross join lateral public.shelf_ranking(p.category, array[c.default_sort]) r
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
revoke all on function public.search_products(text, integer), public.shelf_ranking(text, text[]),
                       public.leaderboard(text, text[], boolean, boolean, integer, text),
                       public.product_rank(text), public.sort_value(public.products, text, boolean) from public;
grant execute on function public.search_products(text, integer), public.shelf_ranking(text, text[]),
                          public.leaderboard(text, text[], boolean, boolean, integer, text),
                          public.product_rank(text), public.sort_value(public.products, text, boolean)
  to anon, authenticated;
