# PackCheck — Design Doc

> Indian Packaged Food Macro & Red-Flag Comparator.
> Source of truth for architecture, data rules and schema. Once `sql/schema.sql` exists, it is the schema source of truth and §8 is kept in sync with it.

---

## 1. Problem

Indian packaged-food labels are noisy, inconsistent, and often hide poor nutrition behind front-of-pack claims ("high protein", "healthy"). Shoppers who track macros need a fast **apples-to-apples** comparison (Brand A milk vs. Brand B milk, toned vs. full cream) without ranking items that can't be compared (milk vs. paneer) against each other.

## 2. Goals / Non-goals

| | |
|---|---|
| **v1 goal** | A portfolio-grade data platform plus a daily personal utility for me and a few friends |
| **v2 goal** | A public web app for Indian consumers, reached without a rewrite |
| **Non-goals (v1)** | Auth, user accounts, user-submitted data, personalised advice, native apps |

## 3. Architecture

```mermaid
flowchart TD
  A["Open Food Facts CSV export<br/>(~1.5 GB gz, downloaded once per run)"] -->|"DuckDB stream, keep needed columns,<br/>filter countries_tags ∋ en:india"| B[("BRONZE<br/>india_raw_&lt;date&gt;.parquet")]
  B --> C["SILVER (dbt-duckdb)<br/>typed, units normalised, deduped"]
  C -->|"fails hard rules"| Q[("Quarantine<br/>code + reason")]
  C --> D["GOLD (dbt-duckdb)<br/>classify, score, red + unknown flags"]
  D --> E["Load → products_staging (Supabase)"]
  E --> F{"Audit gates"}
  F -->|pass| G[("PUBLISH → products<br/>single transaction")]
  F -->|fail| H["Abort: last good data stays live,<br/>workflow fails"]
  E -.-> R[("etl_runs / dq_results")]
  G --> W["Web: search · scan · leaderboard · comparator"]
  R --> W2["Web: Data Health page"]
```

| Step | What happens |
|---|---|
| Extract | Read only the columns we need and keep India rows. Write an immutable, dated Bronze snapshot. |
| Silver | Cast types, convert units (kJ→kcal, sodium g→mg), normalise barcodes, dedupe. Rows that fail the hard rules go to quarantine with a reason. |
| Gold | Map to the taxonomy, compute metrics, red flags and unknown flags. |
| Write-Audit-Publish | Load to staging, run the audit gates, then publish atomically. A bad source dump never reaches users. |
| Observe | Every run writes run stats and DQ check results. The web app shows them publicly. |

## 4. Data source

- **Decided in M0 (evidence: [spikes/m0-source-profile.md](spikes/m0-source-profile.md)):** the **OFF CSV export** (`en.openfoodfacts.org.products.csv.gz`, ~1.5 GB, tab-separated, no quoting). It is downloaded once per run with a single resumable GET, then streamed by DuckDB.

| Candidate | Size | Shape | Outcome |
|---|---|---|---|
| HF Parquet (`openfoodfacts/product-database`) | 7.7 GB | nested `nutriments` list | ❌ remote range scans hit **HTTP 429**. A full download is 5× the CSV. |
| JSONL dump | 13.8 GB | nested | ❌ 9× the CSV for the same rows |
| **CSV export** | **1.5 GB** | flat, one column per nutrient, has `image_url` | ✅ ~20–30 s extract (local, excl. download), < 600 MiB peak, India output 1.9 MB |
| Daily delta JSON (`/data/delta/`) | ~48 MB gz/day (9,074 changed products, 49 India, on 18–19 Nov 2026) | nested; only the last 13 days are kept | ⏸ Not used. The daily CSV snapshot diff already covers it (see §12 and the decision log). |

- **Not in the CSV:** `ingredients_from_palm_oil_n`. Palm oil relies on `ingredients_analysis_tags` alone.
- **Tags are comma-separated strings**, not arrays. Split them with `string_split(col, ',')`.
- All columns are read as text and cast with `TRY_CAST`, so a bad cell becomes NULL instead of failing the run.
- `data_source` column defaults to `'openfoodfacts'`. `code` stays the primary key, so later sources merge onto the same barcode, and `data_source` records where each row came from.

## 5. Layers

| Layer | Where | Format | Retention |
|---|---|---|---|
| Bronze | GitHub Release asset per run (free, no extra account) | Parquet (zstd) | Every snapshot (~700 MB/year at daily runs; see decision log) |
| Silver / Gold | DuckDB inside the Actions runner | DuckDB tables | Ephemeral, rebuilt each run |
| Serving | Supabase Postgres | `products`, `etl_runs`, `dq_results`, `rejected_records` | Current state + run history |

Bronze snapshots make any run reproducible and make backfills possible: re-run Silver and Gold from an old snapshot.

## 6. Data rules

### 6.1 Normalisation
- **Energy:** `energy-kcal_100g` → else `energy-kj_100g / 4.184` → else `energy_100g / 4.184` (OFF stores `energy_100g` in kJ).
- **Sodium (mg):** `sodium_100g * 1000` → else `salt_100g * 400` (salt / 2.5 × 1000). **Sodium wins when both are present.** M0 found 243 India rows where they disagree by more than 0.01 g; sodium is the label's direct value, and salt is often OFF's derived one.
- **Liquids:** OFF stores `*_100g` even for liquids. For `is_liquid` categories, treat the values as per 100 ml (density ≈ 1).
- **Barcode:** keep digits only. Valid lengths are 8, 12, 13 and 14. A bad check digit adds a `dq_warning`; it does not reject the row.
- **Name:** `product_name_en` → `product_name` → `generic_name` → `'Unnamed product'`.
- **`protein_per_100kcal`** = `protein_100g / kcal_100g * 100`. It is **NULL when `kcal_100g < 10`**, which avoids divide-by-zero and huge ratios on near-zero-calorie items.

### 6.2 Three outcomes per row

| Outcome | Rule | Effect |
|---|---|---|
| **Reject → quarantine** | any macro (incl. fibre) < 0 or > 100 g; `kcal_100g < 0` or `> 950`; `4 × protein > 1.15 × kcal + 10` | Not loaded. Logged in `rejected_records` with a reason. |
| **Incomplete** | `protein_100g` or `kcal_100g` is NULL | Loaded and searchable, excluded from leaderboards, shown with a badge |
| **Warning** | `sugars > carbs + 1`; `sat_fat > fat + 0.5`; `fiber > carbs + 1`; bad check digit | Loaded. Added to `dq_warnings[]` and shown in the UI. |

> The `+10` absolute tolerance is deliberate. Without it, a zero-kcal label with trace protein (black tea: 0.1 g protein, 0 kcal) would be rejected. The 950 kcal cap (not 900) leaves room for ghee and oils labelled at 900 after rounding.

### 6.3 Red flags are tri-state (missing data is never treated as safe)

Each flag is evaluated to **true / false / unknown**. True flags go into `red_flags[]`. Flags that can't be computed because the input field is NULL go into `unknown_flags[]`.

| Flag | Solids (/100 g) | Liquids (/100 ml) | Source field(s) | Unknown when |
|---|---|---|---|---|
| `high_sugar` | > 22.5 g | > 11.25 g | `sugars_100g` | NULL |
| `high_sodium` | > 600 mg | > 300 mg | `sodium_mg_100g` (derived) | NULL |
| `high_sat_fat` | > 5.0 g | > 2.5 g | `saturated-fat_100g` | NULL |
| `ultra_processed` | `nova_group = 4` | same | `nova_group` | NULL |
| `contains_palm_oil` | `en:palm-oil` tag | same | `ingredients_analysis_tags` | `en:palm-oil-content-unknown`, `en:may-contain-palm-oil`, or no tag |
| `contains_trans_fat` | > 0.2 g | > 0.2 g | `trans-fat_100g` | NULL |
| `high_additives` | ≥ 5 | ≥ 5 | `additives_n` | NULL or no ingredients |

The sugar, sodium and sat-fat thresholds are the UK FSA front-of-pack "high" thresholds. Trans fat and additives use thresholds defined by this project.

**Unknowns are labelled, not hidden (decided after M0).** M0 showed that only 2,165 of 7,442 rankable products have all 7 inputs known; `nova_group` alone is missing for 70%. So by default, leaderboards show every rankable product, and any product with a non-empty `unknown_flags[]` gets a grey **"unverified"** badge. A **Strict** toggle hides them. "Exclude red flags" removes products with a matching `red_flags[]` entry and never treats an unknown as clean.

### 6.4 Good flags (positive badges)

| Flag | Rule | Source | Notes |
|---|---|---|---|
| `high_fibre` | `fiber_100g >= 6` | `fiber_100g` | Matches the EU "high fibre" claim threshold |
| `source_of_fibre` | `3 <= fiber_100g < 6` | `fiber_100g` | Matches the EU "source of fibre" claim threshold |

Good flags are **opt-in rewards, not safety checks**. A missing fibre value shows "N/A" and gets no badge. It is never added to `unknown_flags[]`, so it never makes a product "unverified".

> `fiber > carbs + 1` is only a **warning**. Indian and EU labels list carbohydrates *excluding* fibre, so high-fibre products (psyllium, bran) can legitimately show fibre above carbs. M0 found 69 such rows.

## 7. Taxonomy (`transform/seeds/category_map.csv`)

Columns: `off_tag, aisle, category, is_liquid, priority`. **When several tags match, the highest `priority` wins.** This keeps `en:flavoured-milks` out of `Milk`, and protein shakes out of `Flavoured Milk`. Unmatched products go to `Other / Other`.

| Aisle | Categories (is_liquid) |
|---|---|
| Dairy | Milk (T), Curd & Yogurt (F), Paneer (F), Cheese (F), Butter & Ghee (F), Ice Cream & Frozen Desserts (F) |
| Protein & Fitness | Protein Bars (F), Protein Powders (F), Ready-to-Drink Shakes (T) |
| Snacks | Biscuits & Cookies (F), Namkeen & Chips (F), Chocolates & Sweets (F) |
| Breakfast & Staples | Breakfast Cereals (F), Oats & Muesli (F), Peanut Butter & Spreads (F), Breads (F), Noodles & Pasta (F), Ready-to-Eat & Instant Mixes (F) |
| Beverages | Juices & Drinks (T), Flavoured Milk (T) |
| Condiments | Sauces & Ketchup (F) |

Leaderboards rank within one `category` only. `aisle` is used for navigation only. Default sort is `protein_100g DESC`. Users can also sort by `protein_per_100kcal DESC`, `fiber_100g DESC` (useful for Breakfast Cereals, Breads, Oats) or `sugars_100g ASC`, which suits categories like Juices where protein means little. A product with no fibre value goes to the bottom of a fibre sort; it isn't treated as 0.

## 8. Schema (`sql/schema.sql`)

```sql
create extension if not exists pg_trgm;

create table if not exists public.products (
  code                 text primary key,          -- normalised barcode
  name                 text not null,
  brand                text,
  aisle                text not null,
  category             text not null,
  is_liquid            boolean not null default false,

  -- Core macros (per 100 g, or per 100 ml when is_liquid)
  -- Plain numeric on purpose: a precision overflow on one bad row would fail the whole batch.
  kcal_100g            numeric,
  protein_100g         numeric,
  carbs_100g           numeric,
  fat_100g             numeric,
  fiber_100g           numeric,                   -- optional: NULL never makes a product 'unverified'
  protein_per_100kcal  numeric,                   -- NULL when kcal_100g < 10

  -- Red-flag inputs
  sugars_100g          numeric,
  sodium_mg_100g       numeric,
  sat_fat_100g         numeric,
  trans_fat_100g       numeric,
  additives_n          smallint,
  nova_group           smallint,
  red_flags            text[] not null default '{}',
  good_flags           text[] not null default '{}',  -- positive badges, e.g. high_fibre
  unknown_flags        text[] not null default '{}',
  dq_warnings          text[] not null default '{}',

  -- Serving & metadata
  serving_size         text,
  serving_quantity_g   numeric,
  image_url            text,
  ingredients_text     text,
  is_incomplete        boolean not null default false,
  data_source          text not null default 'openfoodfacts',
  source_modified_at   timestamptz,               -- OFF last_modified_t
  row_hash             text not null,             -- hash of business columns; enables change detection / SCD2
  first_seen_at        timestamptz not null default now(),
  last_seen_at         timestamptz not null default now(),
  is_active            boolean not null default true,  -- false = dropped from source (soft delete)
  updated_at           timestamptz not null default now(),

  search_vector tsvector generated always as (
    to_tsvector('english', coalesce(name, '') || ' ' || coalesce(brand, ''))
  ) stored
);

create index if not exists idx_products_leaderboard
  on public.products (category, protein_100g desc)
  where is_incomplete = false and is_active;
create index if not exists idx_products_search    on public.products using gin (search_vector);
create index if not exists idx_products_name_trgm on public.products using gin (name gin_trgm_ops); -- typo-tolerant ("amool")
create index if not exists idx_products_red_flags on public.products using gin (red_flags);

-- Staging: same shape, loaded fully each run, audited, then published.
create table if not exists public.products_staging (like public.products including defaults);

create table if not exists public.etl_runs (
  run_id            uuid primary key,
  started_at        timestamptz not null,
  finished_at       timestamptz,
  status            text not null check (status in ('running','published','failed_audit','error')),
  source_snapshot   text,          -- bronze snapshot name
  git_sha           text,
  rows_scanned      bigint,
  rows_india        integer,
  rows_rejected     integer,
  rows_incomplete   integer,
  rows_published    integer,
  rows_deactivated  integer,
  duration_s        integer
);

create table if not exists public.dq_results (
  run_id     uuid references public.etl_runs(run_id) on delete cascade,
  check_name text not null,
  status     text not null check (status in ('pass','warn','fail')),
  observed   numeric,
  threshold  numeric,
  detail     text,
  primary key (run_id, check_name)
);

create table if not exists public.rejected_records (
  run_id  uuid references public.etl_runs(run_id) on delete cascade,
  code    text,
  reason  text not null,
  payload jsonb
);

-- RLS: public read on serving tables only. Staging and rejects stay private.
alter table public.products          enable row level security;
alter table public.products_staging  enable row level security;
alter table public.etl_runs          enable row level security;
alter table public.dq_results        enable row level security;
alter table public.rejected_records  enable row level security;

drop policy if exists "public read" on public.products;
create policy "public read" on public.products   for select to anon, authenticated using (true);
drop policy if exists "public read" on public.etl_runs;
create policy "public read" on public.etl_runs   for select to anon, authenticated using (true);
drop policy if exists "public read" on public.dq_results;
create policy "public read" on public.dq_results for select to anon, authenticated using (true);
```

## 9. Write-Audit-Publish & DQ gates

Audit checks run against `products_staging`. A single `fail` aborts the run before anything is published.

| Check | Fail when |
|---|---|
| `source_volume` | India rows scanned < 10,000 (truncated or broken dump) |
| `row_count_delta` | published rows differ by more than 20% from the last `published` run (skipped on the first run) |
| `pk_unique_not_null` | duplicate or NULL `code` |
| `taxonomy_coverage` | any row missing `aisle` or `category` |
| `incomplete_rate_shift` | % incomplete in any category rises by more than 15 points vs. the last run (warn) |
| `source_freshness` | snapshot older than 8 days (warn) |

**Publish** runs as one transaction: upsert staging → `products`, update `last_seen_at`, and set `is_active = false` on rows missing from this snapshot. `updated_at` changes only when `row_hash` changes. Re-running the same snapshot is a no-op, so runs are idempotent.

## 10. Scheduling & ops

- **GitHub Actions**, `etl.yml`, runs on cron **daily at ~12:00 UTC**. OFF regenerates the CSV daily (`Last-Modified` was 10:18 UTC on 29 Nov 2026), so the run lands after the new export. A daily run also keeps Supabase well clear of its ~7-day inactivity pause. A `workflow_dispatch` input takes a Bronze snapshot name for backfills.
- **Skip unchanged exports:** the run first sends an HTTP `HEAD` for the CSV. If `Last-Modified` / `ETag` matches the last published run's, it stops before the 1.5 GB download, which spares runner minutes and OFF's bandwidth. Recording the skip in `etl_runs` needs a new `status` value (e.g. `skipped_unchanged`). That is a schema change, to be decided in M4/M5. Until then the skip shows only in the Actions log.
- **GitHub disables scheduled workflows** in repos with no commits for 60 days. Re-enable them manually or keep committing.
- **`ci.yml`** runs on every PR: ruff, pytest, and `dbt build` against `tests/fixtures/sample_products.jsonl` (~200 real India rows). CI never touches the real dump.
- **Secrets:** `SUPABASE_DB_URL` and `SUPABASE_SERVICE_ROLE_KEY` live only in GitHub Actions secrets. The frontend uses only the anon key.
- **Alerting:** GitHub's built-in failure email for v1. `etl_runs.status` holds the history.

## 11. Frontend (`web/`, Vite + vanilla JS)

- **Search / scan:** full-text plus trigram search. Manual barcode input accepts 8, 12 and 13 digits and tries both the 12- and 13-digit forms. Live camera scanning (needs HTTPS).
- **Leaderboard:** pick aisle → category, choose a sort metric, see red / unknown / warning badges, and filter out red flags.
- **Comparator:** 2–4 products, Per-100 g / Per-serving toggle, explicit "N/A" for missing values. Missing values are never shown as 0.
- **"Help fill this in on Open Food Facts":** every incomplete product links to its OFF page (`https://in.openfoodfacts.org/product/<code>`). There anyone can add a nutrition photo or values, and the fix reaches PackCheck in the next daily run. M0: 15,140 of 26,471 India products lack protein or kcal.
- **Data Health page:** last run status, rows published, reject reasons, incomplete % per category, and DQ check history. **This is the page to show interviewers.**
- **Footer:** OFF attribution (ODbL) and "not medical advice".

## 12. Stretch (after v1 works)

1. **Reformulation tracker (SCD Type 2):** a `product_history` table written only when `row_hash` changes. It answers questions like "Brand X cut sugar 18% in March".
2. **Incremental loads from OFF delta exports: deferred, not planned.** The publish step's `row_hash` diff already limits writes to changed rows and soft-deletes missing ones. Deltas would only shrink the download (1.5 GB → ~48 MB). They would not improve freshness, because both exports are daily. They would also lose deletes and leave gaps after 13 days.
   - **Revisit if:** the download takes more than ~10 min of a run, the CSV grows past ~5 GB, OFF throttles or retires the full CSV, or the repo goes private and runs eat the Actions minutes.
   - **Measuring it:** proposed `etl_runs.download_seconds` and `source_bytes` columns. This is a schema change, to be decided in M4/M5.
   - **Notes for whoever revisits:** in delta and JSONL records `nutriments` is now `{}` (1 of 9,074 non-empty). Values moved to `nutrition.aggregated_set.nutrients.<name>.value`, which is already normalised (g, kcal; per 100 g or 100 ml). Raw label units (e.g. salt in mg) appear only in `input_sets`. Filter `aggregated_set.preparation = 'as_sold'` (189 of 7,360 were `prepared`). Add a dbt contract test on the units.
3. **Publish the Gold dataset** as an open Parquet release (also meets ODbL share-alike).
4. **LLM category labels for uncategorised products.** M0: 3,889 India products have protein and kcal but no OFF category (93% have a name, 22% have ingredients). Labelling them could raise rankable products from 7,442 to ~11,200.
   - **How:** classify in a Claude Code session (covered by the Pro subscription), not through the API at runtime. The LLM picks from the closed `category_map.csv` list or answers "none fits" with a suggested name. Results go to `transform/seeds/llm_category_labels.csv` (`code`, `category`, `confidence`, `model`, `labelled_at`). They are reviewed as a git diff and committed.
   - **Cascade:** OFF tags → `category_map.csv` → `llm_category_labels.csv` → uncategorised. A manual override always wins. Record `category_source` so the Data Health page can show how many products each source categorised. The UI badges LLM-labelled products as "AI-categorised".
   - **New categories:** the LLM only proposes them. A human adds them to `category_map.csv`.
   - **Eval first:** hide the category of already-categorised products, measure accuracy per category, then hand-check ~100 uncategorised products. The labelled set is better documented than the unlabelled one, so the eval alone overstates accuracy.
   - **Ongoing:** new uncategorised products wait in a queue on the Data Health page (searchable, not ranked) until the next labelling session.
   - **Needs approval at build time:** the `llm_category_labels` seed, plus `category_source` and override schema changes.
5. **Read nutrition-label photos and contribute the values to OFF.** M0: 989 India products missing protein or kcal have an OFF nutrition-label photo (`image_nutrition_url`). Claude reads the table from the photo in a session. A human checks each value against the photo. The values are submitted **to OFF**, not stored in our DB, so they reach PackCheck through the normal daily CSV with no special provenance.
   - **Before building:** check OFF's rules for automated or bulk edits.

## 13. Licensing

OFF data is **ODbL**: attribution is required, and a public derived database must be shared under ODbL. Product images are **CC BY-SA**. The UI must show attribution and a "not medical/nutrition advice" disclaimer.

## 14. Decision log

| Decision | Chosen | Over | Why |
|---|---|---|---|
| Compute engine | DuckDB (single node) | Spark | Millions of source rows, ~tens of thousands after the India filter. It fits on one machine, costs nothing and runs fast. Right-sizing, not habit. |
| Transforms | dbt-duckdb (SQL models + tests + lineage docs) | Ad-hoc pandas | Testable, documented, reviewable SQL; built-in DQ tests |
| Serving DB | Supabase Postgres | BigQuery | Low-latency point lookups for a public app, free tier, RLS |
| Load pattern | Write-Audit-Publish | Direct upsert | A bad upstream dump can't corrupt live data |
| Deletes | Soft delete (`is_active`) | Hard delete | Keeps history and makes source churn visible |
| Bronze storage | GitHub Release assets | S3 / GCS / R2 | Zero cost, no card, no new account |
| Source format (M0) | OFF CSV export, downloaded then streamed locally | HF Parquet remote scan; JSONL dump | Measured: HF returned HTTP 429 on range scans. The CSV is 1/5 the Parquet's size and 1/9 the JSONL's. Extract takes ~20–30 s locally (excluding download) and peaks under 600 MiB. Runner timing comes in M5. |
| Bronze size (M0) | Store every snapshot as a Release asset | Keep the last N only | The India Parquet is **1.9 MB**, so a year of daily snapshots is ~700 MB. With "last N" at a daily cadence, N = 8 would leave only 8 days of backfill history. |
| Schedule | Daily cron at ~12:00 UTC + `HEAD` check that skips unchanged exports | Mon + Thu | Data is at most ~1 day stale instead of up to 4 days. A failed run is recovered the next day. The `row_count_delta` gate compares one day of drift, so anomalies stand out and point to a single day. SCD2 change dates are accurate to ±1 day. The costs are free for a public repo (~150–300 Actions min/month, assuming 5–10 min/run; measure in M5), and the `HEAD` skip avoids re-downloading an export that hasn't changed. Cost: ~30 runs/month means more chances for flaky-failure emails. |
| Fibre (M0) | Optional column + positive `good_flags` | Leave it out; make it a red-flag input | 54% of complete products have it (91% of cereals, 96% of protein bars). It rewards products rather than warning about them, so a missing value must not make a product "unverified". |
| Unknown red-flag inputs (M0) | Show with a grey "unverified" badge plus a Strict toggle | Hide by default | Hiding by default would remove 71% of rankable products (7,442 → 2,165). Labelling keeps the "unknown ≠ safe" rule without emptying the leaderboards. |
| Palm oil `en:may-contain-palm-oil` (M0) | Treat as **unknown** | Treat as flagged | It isn't a confirmed presence, and calling it clean would break the "unknown ≠ safe" rule |
| Incremental loads | Full CSV snapshot each run + `row_hash` diff (upsert changed rows, soft-delete missing) | OFF daily delta JSON (CDC-style) | Deltas save only the download. The hash diff already avoids rewriting unchanged rows, and both exports are daily, so freshness is the same. Deltas carry no deletes, expire after 13 days and need their own JSON flattening because of the `nutriments` → `nutrition` migration. Deferred, with measurable revisit triggers (§12). |
| Categorising uncategorised products (stretch) | LLM labels created in a Claude Code session, stored as a reviewed dbt seed in git | Runtime API call in the pipeline; letting the LLM create categories | The Claude API is billed separately from the Pro subscription, so a runtime call breaks the zero-cost rule. It would also make runs non-deterministic and add a dependency plus a secret. A seed keeps the ETL reproducible and puts every AI label through a git review. New categories need a human because duplicates and one-product categories would break apples-to-apples. Cost: new products wait for the next session. |
| Missing protein / kcal (M0: 15,140 of 26,471 India products) | Leave as N/A. Link to OFF so people can fill it in, and contribute values read from OFF's own label photos (989) back to OFF. | LLM + web search filling in values in our DB | A guessed number ranks a product and looks as trustworthy as a real one, which breaks "unknown ≠ safe". Web values can come from the wrong variant (flavour, pack, older recipe) or confuse per-serving with per-100 g. Each value needs its source found to review it. 7,833 name+brand lookups is tens of thousands of web calls, which is not free. Copying retailer or brand data into a database we publish may break their terms. Fixing data upstream means one source of truth, and the fix arrives in our next run. |
| Barcodes longer than 14 digits (M0: 60 rows) | Load with a `dq_warning` | Reject | They're findable by name. Rejecting would hide real products over a field we don't rank on. Length 12 (UPC-A) never occurs, because OFF stores it zero-padded to 13. |
