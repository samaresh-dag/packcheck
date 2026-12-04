# PackCheck — Design Doc

> Indian Packaged Food Health Comparator: protein, fibre, sugar, sodium and red flags, compared within one shelf.
> Source of truth for architecture, data rules and schema. Once `sql/schema.sql` exists, it is the schema source of truth and §8 is kept in sync with it.

---

## 1. Problem

Indian packaged-food labels are noisy, inconsistent, and often hide poor nutrition behind front-of-pack claims ("high protein", "healthy"). Shoppers need a fast **apples-to-apples** health comparison (Brand A milk vs. Brand B milk, toned vs. full cream) without ranking items that can't be compared (milk vs. paneer) against each other.

PackCheck is about **overall health, not only protein**. Each shelf leads with the nutrient that best separates healthier from less healthy products there: protein for paneer and dal, fibre for oats and atta, sugar for honey and biscuits, sodium for namkeen and instant noodles. Red flags (sugar, sodium, saturated fat, trans fat, palm oil, ultra-processing, additives) apply everywhere.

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
| **CSV export** | **1.5 GB** | flat, one column per nutrient, has `image_url` | ✅ M0 spike: ~20–30 s, < 600 MiB peak (one pass). M2 extract: 43 s, 788 MiB peak (two passes + gzip check). India output 1.8 MB |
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
- **Name:** `product_name` → `generic_name` → `'Unnamed product'`. (The CSV export has no per-language name columns.)
- **Ranking metrics are per 100 g only** (per 100 ml for drinks): `protein_100g` and `fiber_100g`. Gold has no per-kcal ratio (decided after M1, see decision log).

### 6.2 Three outcomes per row

| Outcome | Rule | Effect |
|---|---|---|
| **Reject → quarantine** | any macro (incl. fibre, sodium, salt) < 0 or > 100 g (non-finite values like `nan` count as missing); `kcal_100g < 0` or `> 950`; `4 × protein > 1.15 × kcal + 10`; protein + fat + max(carbs, fibre) > 105 g (mass balance, M6) | Not loaded. Logged in `rejected_records` with a reason. |
| **Incomplete** | `protein_100g` or `kcal_100g` is NULL | Loaded and searchable, excluded from leaderboards, shown with a badge |
| **Warning** | `sugars > carbs + 1`; `sat_fat > fat + 0.5`; `fiber > carbs + 1`; bad check digit; barcode length not 8/12/13/14; NOVA outside 1–4; liquid rerouted for exceeding its kcal cap; **`implausible_low_sugar`**: sugar below the shelf's sanity floor (`categories.min_sugars_100g`: Honey 60 g, Jams 40, Dry Fruits 20) unless the shelf's own `sugar_floor_exempt_pattern` explains it (Jams: sugar-free claims; Dry Fruits: nuts / trail mix / panchmeva; Honey: nothing); **`implausible_low_sodium`** (M6): sodium below the shelf's floor (`categories.min_sodium_mg_100g`: Noodles, Namkeen, Sauces, Butter 100 mg; Ready-to-Eat 50) unless `sodium_floor_exempt_pattern` explains it (idiyappam, vinegar, unsalted butter…) | Loaded. Added to `dq_warnings[]` and shown in the UI. For `implausible_low_sugar` / `implausible_low_sodium` the value is also treated as **unknown** (`high_sugar` goes to `unknown_flags`), so a data-entry error can't top a lowest-sugar leaderboard. |

> Hard rejects catch the **impossible** (> 950 kcal). Sanity floors catch the **implausible for this shelf**: honey labelled 0.9 g sugar at 319 kcal can't be right, because honey's calories *are* its sugar (Codex: fructose + glucose ≥ 60 g/100 g). Ascending sorts (lowest sugar first) are exactly where such errors would float to the top. M3: 9 honeys, 3 jams and 13 dry fruits flagged.

> The `+10` absolute tolerance is deliberate. Without it, a zero-kcal label with trace protein (black tea: 0.1 g protein, 0 kcal) would be rejected. The 950 kcal cap (not 900) leaves room for ghee and oils labelled at 900 after rounding.

### 6.3 Red flags are tri-state (missing data is never treated as safe)

Each flag is evaluated to **true / false / unknown**. True flags go into `red_flags[]`. Flags that can't be computed because the input field is NULL go into `unknown_flags[]`.

| Flag | Solids (/100 g) | Liquids (/100 ml) | Source field(s) | Unknown when |
|---|---|---|---|---|
| `high_sugar` | > 22.5 g | > 11.25 g | `sugars_100g` | NULL, or below the shelf's sanity floor (`implausible_low_sugar`) |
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

## 7. Taxonomy (dbt seeds in `transform/seeds/`)

Five normalised seeds, like a small star schema:

| Seed | Grain | Columns |
|---|---|---|
| `categories.csv` | one row per category (dimension) | `category, aisle, is_liquid, match_priority, display_order, max_kcal_100g, default_sort`, sanity floors (`min_sugars_100g`, `min_sodium_mg_100g` + exemptions) and form caps (`max_fat_100g`/`fat_cap_category`, `max_protein_100g`/`protein_cap_category`) |
| `category_tag_map.csv` | one row per OFF tag | `off_tag, category` |
| `category_name_rules.csv` | one row per regex rule | `rule_id, category, applies_to, pattern, exclude_pattern, rule_priority` |
| `category_form_redirects.csv` | one row per powder/prep tag | `off_tag, redirect_category, reason` |
| `category_overrides.csv` | one row per barcode (reviewed fix) | `code, category, reason` |

`is_liquid` lives **only** on the category, so nothing can disagree with its category about solid vs. liquid.

### Classification precedence

```text
1. Override name rules  (applies_to = all)     brand & safety knowledge beats OFF tags
      infant food → Other (never ranked) · Bournvita/Horlicks/Glucon-D → Health Drink Mixes
      "Dairy Milk" → Chocolates · milk powder/whitener → Milk Powder & Whiteners
      namkeen words (bhujia, mixture, sev…) → Namkeen · muesli/granola → Muesli · oats → Oats
      (M3: OFF India tags poha, namkeen mixtures and muesli alike as en:breakfast-cereals)
      curd/dahi/doi → Curd (OFF tags most dahi as en:yogurts) · ghee → Ghee (OFF tags ghee en:butters)
      buttermilk/chaas → Buttermilk · lassi → Lassi (OFF tags both as yogurt drinks)
      laddoo/barfi/halwa…, chikki/gajak → Sweets (beat en:ghee / en:peanuts tags)
      roasted chana / chana jor → Roasted Chana (OFF tags most as plain pulses)
      (podium audit, M6) the NAME says what it is when OFF's tags or a flavour word mislead:
      whey/isolate/casein → Protein Powders ("Cookies & Cream Whey" ranked #1 on Biscuits)
      soya chunks → Soya Chunks (Pushp tagged en:soybean-flours) · butter → Butter (Amul tagged en:cheeses)
      noodles/ramen/hakka → Noodles · spaghetti/penne/vermicelli → Pasta (OFF tags both 'noodles,pastas')
      instant dosa/idli/gulab jamun mix, custard powder → Ready-to-Eat
      papad → Papad (aam papad → Sweets) · raw poha, idiyappam, puffed rice, edible oils, seasoning sachets → Other
      like-for-like vetoes → Other: PB powder, cocoa powder, vinegar, tomato purée, glucose powder (Glucon-D),
      gum and mints, plant-based curd/yogurt/cheese, chicken crisps, baking compound and choco chips
      popcorn, murukku, boondi, thattai, banana chips → Namkeen
2. OFF tag map          highest match_priority wins (unique ⇒ no ties); tags normalised first
                        (lowercase, spaces → hyphens: 'en:Whey protein' = en:whey-protein)
3. Fallback name rules  (applies_to = untagged) only if no tag matched
4. Other                category_source = 'none' → searchable, never ranked
        │
        ▼  if the winner is a LIQUID category:
   a. carries a form-redirect tag (en:dried-products-to-be-rehydrated, …) → redirect_category
        ("form beats category"; never applied to solid winners, so noodles are unaffected)
   b. kcal_100g > max_kcal_100g (cap: 150 Milk, 100 Buttermilk, 200 others) → best SOLID name rule, else Other
        (a liquid can't be 463 kcal/100 ml: it's a powder, a concentrate or a data error) + dq_warning
   (a before b: the redirect tag says what the product IS; the cap only says what it ISN'T)
   c. any winner with fat_100g > max_fat_100g → fat_cap_category (Dal & Pulses > 10 g → Namkeen & Chips:
        fried dal namkeen carries raw dal's OFF tags but has ~30 g fat vs ~1 g; M3: 27 products)
   d. protein_100g > max_protein_100g → protein_cap_category (Biscuits, Cakes, Ice Cream, Sweets
        > 50 g → Protein Powders: no biscuit reaches 50 g; a whey powder named "Cookies And Cream"
        (~70 g) does. Chocolates > 20 g → Other: real chocolate tops out near 15 g, above it the
        product is a protein snack bar or a peanut spread). Papad uses the fat cap: > 10 g is a
        fried papad snack → Namkeen & Chips (raw papad ~1 g).
5. category_overrides   a reviewed per-barcode fix, applied LAST and final: category_source = 'manual'.
        Only where OFF data is wrong in a way no rule can safely catch (Mountain Dew tagged
        en:cheeses; Isopure whey named only "Dutch Chocolate"). Each row states its reason.
```

`category_source` records how a product was classified: `off_tag | name_rule | manual | none`. The UI marks `name_rule` as **"auto-classified"**; `manual` (a reviewed override) gets no badge.

### Categories

An **aisle** is a menu heading; a **category** (shelf) is one leaderboard. Products are only ever ranked against their shelf-mates. Default sort in brackets: P = protein ↓, F = fibre ↓, S = sugar ↑, Na = sodium ↑; (L) = liquid, per 100 ml.

| Aisle | Categories |
|---|---|
| Dairy | Milk (L, P) · Milk Powder & Whiteners (P) · Curd (P) · Yogurt (S) · Buttermilk (L, Na) · Lassi (L, S) · Paneer (P) · Cheese (P) · Butter (Na) · Ghee (none) · Ice Cream & Frozen Desserts (S) · Flavoured Milk (L, S) |
| Protein & Fitness | Protein Bars (P) · Protein Powders (P) · Ready-to-Drink Shakes (L, P) |
| Snacks | Biscuits & Cookies (S) · Namkeen & Chips (Na) · Roasted Chana (P) · Papad (Na) · Chocolates (S) · Sweets (S) · Cakes & Bakery (S) |
| Breakfast & Staples | Breakfast Cereals (S) · Oats (F) · Muesli (F) · Breads (F) · Noodles (Na) · Pasta (F) · Ready-to-Eat & Instant Mixes (Na) |
| Spreads & Sweeteners | Peanut & Nut Butters (P) · Spreads (S) · Honey (S) · Jams (S) |
| Pulses & Flours | Dal & Pulses (P) · Soya Chunks (P) · Flours & Atta (F) |
| Nuts, Seeds & Dry Fruits | Nuts (P) · Seeds (F) · Dry Fruits (S; nut + fruit mixes included) · Makhana (Na) |
| Beverages | Juices (L, S) · Soft Drinks (L, S) · Health Drink Mixes (S) |
| Condiments | Sauces & Ketchup (Na) |
| Other | Other: unmatched products, plus a veto target (infant food, cream, generic yogurt drinks, raw poha) |

**Mapping rule:** only *specific* OFF tags are mapped (`en:almonds`, `en:dates`, `en:chia`, `en:fox-nuts`). The one deliberate exception is `en:pulses`, guarded by the Dal & Pulses fat cap. Edible-oil tags are vetoed to Other (mustard oil tagged `en:ghee` otherwise reached Ghee). Generic parents are not mapped: `en:seeds` also covers rice, quinoa and chana; `en:nuts` covers groundnut chutney; `en:dried-fruits` covers banana chips and cereal. Name rules catch what specific tags miss.

**Coverage (M3, full India subset, complete products only):** 4,000 by tag + 3,310 by name rule = **7,310 rankable** across 42 shelves; 3,775 remain in Other (mostly spices, oils, tea/coffee, rice, pickles and frozen meat, judged not useful to rank per 100 g). Zero liquid-category products exceed their kcal cap.

Leaderboards rank within one `category` only; `aisle` is navigation only. Four sorts: `protein_100g DESC`, `fiber_100g DESC`, `sugars_100g ASC`, `sodium_mg_100g ASC`. Each shelf opens on its `default_sort`, chosen from M3 data as the nutrient with the widest healthy-vs-unhealthy spread *within* that shelf (P90 − P10: sodium spans 800–3,700 mg on Namkeen, Noodles, Sauces and Ready-to-Eat; sugar 14–65 g on sweet shelves). Users can switch to any sort. Ghee has no default: every nutrient varies by under 1 g across ghee labels, so a ranking would only reflect noise.

**Product families (pack sizes, after M6 launch).** One product often has one barcode per pack size (Khetika Makhana 100 g and 200 g; Horlicks Classic Malt in 8 sizes), and each used to take its own leaderboard spot. `gold_product_families` groups barcodes that share the shelf, the brand, identical nutrition per 100 g (≥ 5 of 7 core values known) and ≥ 75% of name words once pack sizes and packaging words are stripped. Leaderboards rank one representative per family (most complete label, then newest edit) and say "N pack sizes"; the product page lists the others; every barcode still searches and scans to its own page and shows its family's rank. Real data: 292 products in 125 families.

Ordering rules for every sort (M6 queries, tested there):
- A NULL value always goes **last** (`NULLS LAST`; Postgres puts NULLs first in `DESC` by default). Unknown is never "best".
- On ascending sorts, a product with a warning on that nutrient (`implausible_low_sugar`) sorts after every verified product, then by value.

## 8. Schema ([`sql/schema.sql`](../sql/schema.sql), the source of truth)

The SQL file is the only copy, so this section can't drift from it. `tests/test_schema.py` proves it's idempotent (it applies twice) and locked down (`anon` access).

| Table | Grain | Read by web (`anon`)? | Purpose |
|---|---|---|---|
| `products` | one row per barcode | ✅ select only | Serving table: macros, flags, `category_source`, `countries[]`, FTS + trigram search |
| `categories` | one row per shelf | ✅ select only | Shelf metadata for navigation and leaderboards: `aisle`, `is_liquid`, `display_order`, `default_sort`. Published from the dbt seed in the same transaction as `products` (M4) |
| `products_staging` | same as `products` | ❌ | Write-Audit-Publish landing zone (§9) |
| `etl_runs` | one row per pipeline run | ✅ | Run status, row counts, source sha256, git sha |
| `dq_results` | run × check | ✅ | Audit-gate outcomes for the Data Health page |
| `rejected_records` | one row per rejected product per run | ❌ | Quarantine, with the reason and raw payload |

Notable choices: macros use plain `numeric` (one overflow can't fail a batch); `row_hash` enables change detection / SCD2; `is_active` is a soft delete; `nova_group` has a check constraint for 1–4; `categories.default_sort` is constrained to the four sorts the UI implements; RLS policies are dropped and recreated so re-runs never fail.

## 9. Write-Audit-Publish & DQ gates

Implemented in `pipeline/load.py` (gates) and `pipeline/run.py` (orchestration), M4.

```mermaid
flowchart LR
  L["advisory lock<br/>(one run at a time)"] --> S["etl_runs: running"]
  S --> X["extract → Bronze"] --> D["dbt build"]
  D -->|"a data test fails"| FA["failed_audit"]
  D --> W["WRITE: truncate + COPY<br/>→ products_staging"]
  W --> A["AUDIT: gates → dq_results<br/>+ rejected_records (commit)"]
  A -->|"any fail"| FA
  A --> P["PUBLISH (1 txn): upsert changed,<br/>soft-delete missing, sync categories,<br/>etl_runs = published"]
  X & D & W -.->|"exception"| E["error"]
```

Audit checks run against `products_staging`. A single `fail` aborts the run before anything is published. `warn` is recorded and shown on the Data Health page, never enforced.

| Check | Fail when |
|---|---|
| `source_volume` | India rows scanned < 10,000 (truncated or broken dump) |
| `row_count_delta` | published rows differ by more than 20% from the last `published` run (skipped on the first run). If OFF really did drop or add that many, `--accept-row-delta` records it as `warn` for that one run |
| `pk_unique_not_null` | duplicate or NULL `code` |
| `taxonomy_coverage` | any row missing `aisle` or `category` |
| `incomplete_rate_shift` | % incomplete in any category rises by more than 15 points vs. the last run (warn) |
| `source_freshness` | snapshot older than 2 days (warn). Daily runs, so this tolerates one missed or skipped day (e.g. OFF didn't refresh) and flags a stuck pipeline on day 3. |
| `category_known` | any `products_staging.category` missing from the categories seed that this same transaction publishes (fail). Replaces a foreign key, which soft-deleted products naming a retired shelf would break |
| `numeric_cast_failures` | any non-empty numeric source cell fails `TRY_CAST` to a number (warn); more than 1% of a column's non-empty cells fail (fail) |
| `required_not_null` (M4) | any NOT NULL column of `products` is NULL in staging (fail). The column list is read from the catalog, so it can't drift from `schema.sql`. Staging has no constraints, so without this a NULL `name` would crash the publish (`error`) instead of failing the audit with a reason |
| `constraints_ok` (M4) | staging rows (and the categories seed) would break a CHECK / NOT NULL of the live tables, or the seed repeats a `display_order` (fail). Probed by inserting into a constraint-only copy inside a rolled-back savepoint, so Postgres itself judges them and a CHECK added later is covered with no code change. Without it a `nova_group` of 7 passed every gate and then crashed the publish (`error`) (M4 review) |
| `snapshot_not_older` (M4) | the snapshot is older than the live data (`max(last_seen_at)`) (fail). `--allow-older` turns it into a deliberate rollback (warn) |
| `dbt_tests` (M4) | any dbt data test fails, incl. the golden-set precision gate (fail: Gold is never staged). An erroring or skipped model is a broken build (`error`), not a verdict |

`incomplete_rate_shift` compares shelves with ≥ 20 products on both sides (a 5-product shelf moves 20 points on one product) against what's live, which is the last published run.

`TRY_CAST` turns unparseable text (e.g. `"12g"`) into NULL instead of crashing the run. Without this check that would be silent: products would quietly drop to "N/A". M0 found **0** failures across all 15 numeric columns (~150k filled cells), because OFF computes the `_100g` fields itself. So a non-zero count means OFF changed its export format. To count failures, **Bronze keeps numeric columns as raw text**, and Silver does the `TRY_CAST` (the M0 spike cast during extract). Each run, the per-column counts go to `dq_results`, so the Data Health page shows them. Unparseable values stay NULL. They are not "repaired" by guessing (no LLM), only by a deterministic SQL fix if a clear pattern shows up (e.g. a comma decimal `"7,2"`).

**Publish** runs as one transaction: upsert staging → `products`, update `last_seen_at`, and set `is_active = false` on rows missing from this snapshot. `updated_at` changes only when `row_hash` changes (or a product comes back). `first_seen_at` / `last_seen_at` are the **snapshot's date**, not the clock, and the upsert's `WHERE` skips rows whose hash, activity and `last_seen_at` are unchanged, so re-running the same snapshot writes **zero row versions** (tested via `xmin`; real data: `n_tup_upd = 0`). `last_seen_at` never moves backwards, even in a rollback (`first_seen_at` is also never lowered by a rollback: it means "first seen by this database"). `etl_runs.status = 'published'` commits in the same transaction, so the status can't claim data that isn't there. The same transaction syncs `categories` to the seed (delete retired shelves, upsert changed ones; unchanged rows aren't touched), so a retired shelf disappears with its products; `display_order` uniqueness is deferred to commit so two shelves can swap order (tested).

## 10. Scheduling & ops

- **GitHub Actions**, `etl.yml`, runs on cron **daily at 12:17 UTC** (`:17` avoids the top-of-hour queue). OFF regenerates the CSV daily (`Last-Modified` was 10:18 UTC on 29 Nov 2026), so the run lands after the new export. A daily run also keeps Supabase well clear of its ~7-day inactivity pause (a skipped day still writes its `etl_runs` row). Manual `workflow_dispatch` inputs: `snapshot` (backfill: a Bronze file name, fetched from its Release), `allow_older`, `accept_row_delta`, `force`. Inputs reach the shell only through `env:`, never `${{ }}` inside `run:` (no script injection, tested).

```mermaid
flowchart LR
  C["cron 12:17 UTC<br/>or manual"] --> H{"HEAD: ETag = last<br/>published run's?"}
  H -->|yes| K["etl_runs: skipped_unchanged<br/>(green, ~2 s)"]
  H -->|no| G["GET 1.5 GB, size-checked,<br/>3 tries"] --> R["extract → dbt → WAP (M4)"]
  B["backfill input"] --> RD["gh release download"] --> R
  R --> A["Bronze → Release bronze-YYYY-MM<br/>(always, never overwritten)"]
  R -->|"failed_audit / error"| E["red run → GitHub email"]
```
- **Skip unchanged exports (M5):** the run first sends an HTTP `HEAD` for the CSV. If its `ETag` (else `Last-Modified`) matches the last **published** run's `etl_runs.source_etag`, it records `skipped_unchanged` and stops before the 1.5 GB download, which spares runner minutes and OFF's bandwidth. After a `failed_audit` or `error` the same export is retried, because the fix may be in our code. The version stored is the GET's own `ETag`, in case the export changed between HEAD and GET.
  - **A stalled export is red, not green (M5 review):** a skip also records `source_freshness`; if the live snapshot is more than 3 days old, it fails and the run exits 1, so GitHub emails. Otherwise OFF silently stopping its export would look like a month of healthy green skips.
  - **Rollbacks stick (M5 review):** a backfill with `allow_older` HEADs OFF and stores the *current* export's ETag on its run. The next daily run then sees "unchanged" and skips, instead of re-downloading and republishing the export that was just rolled back. The next export OFF publishes loads as usual (and faces the gates again).
- **Same-date snapshots on a fresh runner (M5 review):** extract's immutability guard (M2) compares against a file on disk, and a runner's disk starts empty. So daily runs first `prefetch` the last 3 days' archived snapshots; a different dump claiming an archived date is then refused before publishing (`error`). `upload` also compares bytes with any archived file of the same name (M2 writes byte-identical files for the same dump) and fails loudly on a difference, so a Release copy can never silently differ from the data that went live. To replace one deliberately: delete the asset, re-run with `force` (which in production means both "download even if unchanged" and "let extract replace a same-date snapshot").
- **Idle connection (M5 review):** the run holds one Postgres session (for the advisory lock) while it downloads, extracts and builds for several minutes. GitHub-hosted runners are Azure VMs, whose NAT silently drops idle TCP flows after ~4 min, so the connection sends TCP keepalives every 30 s (plus a 30 s connect timeout for a paused Supabase project).
- **GitHub disables scheduled workflows** in public repos with no activity for 60 days. Each scheduled run calls the "enable workflow" API on itself (`actions: write`), the approach the keepalive-workflow action uses instead of dummy commits. If GitHub still pauses it, re-enable it in the Actions tab; the missed days are recovered by the next run, since each snapshot is a full export.
- **Supabase connection:** the free tier's direct connection is IPv6-only and GitHub runners have no IPv6, so the secret is the **Session pooler** URL (port 5432). Session mode keeps one server connection per client, so the run's advisory lock holds; the transaction pooler (6543) would not.
- **`ci.yml`** runs on every PR: ruff, pytest, then the real pipeline on `tests/fixtures/off_sample.tsv` (763 real OFF rows, byte-copied): extract → Bronze → `dbt build`, including the golden-set precision gate. CI never touches the real dump.
- **Secrets:** the pipeline's only secret is the repository secret `PACKCHECK_DB_URL` (it needs no service-role key: it writes over a Postgres connection), given to the one workflow step that runs the pipeline. The frontend uses only the anon key. The URL it must be a **direct or session-mode** connection (port 5432), because the run's advisory lock is per session and a transaction pooler would drop it.
- **Run states (M4):** `running` → `published` | `failed_audit` | `error`. The row opens before extract, so a failure in any stage is recorded. A runner killed mid-run leaves `running`; the next run (which holds the lock, so it knows nobody else is running) marks it `error`.
- **Alerting:** GitHub's built-in failure email for v1: `pipeline.run` exits 1 on `failed_audit` or `error`, so the workflow goes red. `etl_runs.status` holds the history, and each run's JSON result goes to the Actions job summary.

## 11. Frontend (`web/`, Vite + vanilla JS)

- **Search / scan:** a query that names a shelf ("oats", "chips", "dahi", "atta") opens that shelf's ranked leaderboard (user feedback: people searching "oats" want the ranking, not a loose list); plural-insensitive, exact shelf name wins, an ambiguous word ("protein") or a brand stays a product search, and the shelf page links to "search all products" instead. Otherwise full-text plus trigram search. Manual barcode input accepts 8, 12 and 13 digits and tries both the 12- and 13-digit forms. Live camera scanning (needs HTTPS): the camera is asked for 1080p with continuous focus (iPhones default to 640×480, which forces the packet too close to focus), an ultra-wide lens is swapped for the main back camera, a hint appears after 6 s without a read, and a decoder that keeps failing says so instead of spinning. Tested end to end with Chromium's fake camera playing a generated EAN-13 video, on both the native `BarcodeDetector` and the zxing-wasm path used by iPhone Safari, under the production CSP (user report after launch: typed barcodes worked, scans didn't).
- **Leaderboard:** pick aisle → category, choose a sort metric, see red / unknown / warning badges, and filter out red flags.
- **Comparator:** 2–4 products, Per-100 g / Per-serving toggle, explicit "N/A" for missing values. Missing values are never shown as 0. **After launch (user feedback):** verdict cards per product (rank on its shelf from `product_rank`, nutrients won out of those with a winner, red flags and unverified checks; deliberately no composite "health score", which would hide the tradeoffs); every product's fingerprint overlaid on one chart, each spoke scaled to the highest value among the products shown (on the fixed scales every paneer is the same thin protein spike), one colour **and** one line style per product so colour is never the only cue; every table row says "more is better" or "less is better", the shelf's default-sort nutrient is starred, rows no label reports fold into one note, and flags are named; remove (✕) and add (search) right on Compare, plus Share (native sheet, else copy link). The URL is the comparison, so a shared link reproduces it exactly. **Brand first (user feedback):** shoppers remember the brand, not the product name, so every list row, product page and Compare card leads with the brand (first of OFF's comma-separated brands, upper-cased by CSS so screen readers still read the word) with the product name underneath; a product with no brand falls back to its name.
- **"Help fill this in on Open Food Facts":** every incomplete product links to its OFF page (`https://in.openfoodfacts.org/product/<code>`). There anyone can add a nutrition photo or values, and the fix reaches PackCheck in the next daily run. M0: 15,140 of 26,471 India products lack protein or kcal.
- **Data Health page:** last run status, rows published, reject reasons, incomplete % per category, and DQ check history. **This is the page to show interviewers.**
- **Footer:** OFF attribution (ODbL) and "not medical advice".
- **Read API (M6, `sql/schema.sql`):** the browser holds only the anon key and calls `search_products(q)` (full-text + trigram; barcodes tried in 12- and 13-digit form), `leaderboard(shelf, sort, strict, exclude_red, max_rows, low_fat)` (NULL or implausible values always last; incomplete and inactive never ranked; `low_fat` keeps only fat ≤ 3 g per 100 g, ≤ 1.5 g per 100 ml for drinks, and hides unknown fat), and the views `shelf_health` and `reject_reason_counts`. All read-only, `SECURITY INVOKER` except the reject-count view, row-capped, tested as `anon` in `tests/test_api.py`.
- **Routing and data flow (M6):** hash routes (`#/shelf/Paneer`, `#/p/<code>`, `#/compare?c=a,b`) so Cloudflare Pages serves one static `index.html` with no rewrite rules; every view renders into a fresh container so a slow request can't overwrite the next page; untrusted OFF text always goes through `esc()` (tested with a script-tag product name).
- **Performance (M6, Lighthouse mobile, slow 4G):** Performance 96–100 and Accessibility 100 on Home, About, a shelf and a product page; LCP ≈ 1–2 s, CLS 0. Done by shipping Home's hero as static HTML, a self-hosted preloaded font, route-level code splitting (first screen 66 KB gzipped JS + CSS, of which 55 KB is supabase-js, plus the 75 KB font), and the barcode decoder (≈ 415 KB WebAssembly) loading only on the Scan page. CI fails below 90.
- **Visual direction (decided before M6): "Masala Pop".** Turmeric ground `#FFD93D`, ink `#1B1035`, magenta `#D6246E`, leaf green `#0E7C4A` for "clean"; Bricolage Grotesque; thick ink borders, hard offset shadows, rotated stickers, a tilted marquee of shelf names; headline "Kya hai is packet mein?". Each product gets a **nutrient fingerprint** (an SVG drawn from its own protein, fibre, sugar, sodium and sat fat) so the UI never depends on Open Food Facts photos, which are user-uploaded and often missing. Motion is CSS only and switches off under `prefers-reduced-motion`. Mockups: three directions compared on a design canvas, user chose this one.
- **Home is the default page; the story is "About us":** every visit lands on Home, where search, scan and the shelves need no scrolling (user decision: nobody should scroll past a story to find a product). An **About us** button in the header opens the scroll story as its own page, with "← Home" to return: five chapters told with real numbers: 26,546 packets → "Milk is not paneer" (shelf medians 3.2 g vs 18.6 g protein) → "58% of labels skip a number" (unknown ≠ safe, link to fix it on OFF) → the 7 red flags → "Pick a shelf". Each chapter is exactly one screen in one colour and the page snaps between them (user feedback after launch: two colours on one laptop screen looked unfinished); chapter dots on the right show position and jump. Entrances are staged per chapter (headline wipes up from a mask, then pieces follow; numbers count, cards slide in, squares turn hollow, stickers stamp), triggered by an IntersectionObserver so Chrome, Safari and Firefox behave the same, with no library. Reduced motion or no IntersectionObserver: everything is simply shown. The chapter-3 headline follows the live missing-data share, so it can't go stale.
- **Curiosity interactions, one per screen:** press-down buttons (the hard shadow collapses), a scan "stamp" with a short vibration, long-press a leaderboard row to fly it into the Compare tray, an "unverified" badge that flips to list the missing numbers, tappable fingerprint spokes (the value; a doubtful value reads as unknown), a rank sticker that peels back to reveal the shelf's #1, Compare bars that race from 0, and Data Health gate tiles that flip to show today's check. Each is CSS + a few lines of JS and switches off under `prefers-reduced-motion`; none hides information that isn't also reachable by a plain tap or screen reader.

## 12. Stretch (after v1 works)

1. **Reformulation tracker (SCD Type 2):** a `product_history` table written only when `row_hash` changes. It answers questions like "Brand X cut sugar 18% in March".
2. **Incremental loads from OFF delta exports: deferred, not planned.** The publish step's `row_hash` diff already limits writes to changed rows and soft-deletes missing ones. Deltas would only shrink the download (1.5 GB → ~48 MB). They would not improve freshness, because both exports are daily. They would also lose deletes and leave gaps after 13 days.
   - **Revisit if:** the download takes more than ~10 min of a run, the CSV grows past ~5 GB, OFF throttles or retires the full CSV, or the repo goes private and runs eat the Actions minutes.
   - **Measuring it (M5):** `etl_runs.download_seconds` and `source_bytes` are recorded every run. Measured: 1,476 MiB in 184 s on a home connection; **59 s on a GitHub runner** (whole run 188 s, so the delta-load revisit trigger of ~10 min is far away).
   - **Notes for whoever revisits:** in delta and JSONL records `nutriments` is now `{}` (1 of 9,074 non-empty). Values moved to `nutrition.aggregated_set.nutrients.<name>.value`, which is already normalised (g, kcal; per 100 g or 100 ml). Raw label units (e.g. salt in mg) appear only in `input_sets`. Filter `aggregated_set.preparation = 'as_sold'` (189 of 7,360 were `prepared`). Add a dbt contract test on the units.
3. **Publish the Gold dataset** as an open Parquet release (also meets ODbL share-alike).
4. **LLM category labels for uncategorised products.** M0: 3,889 India products have protein and kcal but no OFF category (93% have a name, 22% have ingredients). Labelling them could raise rankable products from 7,442 to ~11,200. **Update (M1):** the name-rule fallback now classifies ~2,330 of them deterministically, and ~5,100 complete products fall outside the taxonomy (nuts, spices, oils, flours). LLM labels would target what's left after name rules, plus proposed new categories.
   - **How:** classify in a Claude Code session (covered by the Pro subscription), not through the API at runtime. The LLM picks from the closed `categories.csv` list or answers "none fits" with a suggested name. Results go to `transform/seeds/llm_category_labels.csv` (`code`, `category`, `confidence`, `model`, `labelled_at`). They are reviewed as a git diff and committed.
   - **Cascade (fits the M1 precedence in §7):** override name rules → OFF tag map → fallback name rules → `llm_category_labels.csv` → Other. The liquid kcal cap and form redirects still apply afterwards. `category_source` gains an `llm` value (schema change, approve at build time). Record `category_source` so the Data Health page can show how many products each source categorised. The UI badges LLM-labelled products as "AI-categorised".
   - **New categories:** the LLM only proposes them. A human adds them to `categories.csv` (+ tag map / name rules).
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
| Source format (M0) | OFF CSV export, downloaded then streamed locally | HF Parquet remote scan; JSONL dump | Measured: HF returned HTTP 429 on range scans. The CSV is 1/5 the Parquet's size and 1/9 the JSONL's. Extract takes ~20–30 s locally (excluding download) and peaks under 600 MiB. **Runner (M5, first production run, 4 Dec 2026):** download 1,477 MiB in 59 s; whole job 188 s including setup, extract, dbt and publish of 26,546 rows. |
| Bronze size (M0) | Store every snapshot as a Release asset | Keep the last N only | The India Parquet is **1.9 MB**, so a year of daily snapshots is ~700 MB. With "last N" at a daily cadence, N = 8 would leave only 8 days of backfill history. |
| Schedule | Daily cron at ~12:00 UTC + `HEAD` check that skips unchanged exports | Mon + Thu | Data is at most ~1 day stale instead of up to 4 days. A failed run is recovered the next day. The `row_count_delta` gate compares one day of drift, so anomalies stand out and point to a single day. SCD2 change dates are accurate to ±1 day. The costs are free for a public repo (~150–300 Actions min/month, assuming 5–10 min/run; measure in M5), and the `HEAD` skip avoids re-downloading an export that hasn't changed. Cost: ~30 runs/month means more chances for flaky-failure emails. |
| Fibre (M0) | Optional column + positive `good_flags` | Leave it out; make it a red-flag input | 54% of complete products have it (91% of cereals, 96% of protein bars). It rewards products rather than warning about them, so a missing value must not make a product "unverified". |
| Uncategorised products (M0) | A name-rule fallback classifier + `category_source` | Ranking only OFF-tagged products; an ML classifier | Recovers ~1,550 products with rules that can be explained and tested. An ML model is overkill for v1 and harder to defend. |
| Country scope (M0) | India only, with a `countries[]` column and a config-driven filter | US + EU now | The US alone is 1M+ rows (~38× India) and won't fit the Supabase free tier. The taxonomy and label norms are country-specific. Expanding later is a config change plus a serving upgrade. |
| Taxonomy seeds (M1) | 4 normalised seeds; `is_liquid` only on the category | One wide `category_map.csv` | A tag can't disagree with its category about solid vs. liquid. Unique priorities make ties impossible, and dbt tests enforce it. |
| Brand/safety override rules (M1) | Name rules with `applies_to = all` beat OFF tags | Trusting OFF tags | M1 simulation: Bournvita was tagged Flavoured Milk, infant formula Milk, and Glucon-D an energy drink. Ranking infant food is a safety issue. |
| Liquid plausibility cap (M1) | `max_kcal_100g` per liquid category → re-route | Trusting kcal | Red Bull at 463 kcal/100 ml and Protinex powder in "Ready-to-Drink Shakes" would have topped leaderboards. Physical plausibility is a data-quality rule. |
| Test fixture (M1) | 212 real rows byte-copied, selected per edge case, checked in | Hand-written rows; a random sample | Real format quirks with guaranteed edge-case coverage (tests assert each case is present). Deterministic via `hash(code)`. |
| Staging table (M1) | Same columns, **no** PK/NOT NULL/indexes | `LIKE … INCLUDING ALL` | Bad rows must land so audits can report them (`failed_audit`), not crash the load (`error`). No GIN rebuild cost on each reload. |
| Grants (M1) | `REVOKE ALL`, then `GRANT SELECT` on serving tables | Relying on RLS | Supabase grants ALL to `anon` by default, and TRUNCATE bypasses RLS. Tests reproduce Supabase defaults and assert the exact privilege set. |
| Ranking metric (after M1) | Per 100 g only: `protein_100g`, `fiber_100g` | Also `protein_per_100kcal` (protein density) | It's simpler to explain, and it matches the numbers printed on the pack. It also removes a derived column and its divide-by-zero guard. Cost: "protein per calorie" comparisons (e.g. paneer vs. whey) aren't available. They can be computed in the app later without a schema change. |
| Unknown red-flag inputs (M0) | Show with a grey "unverified" badge plus a Strict toggle | Hide by default | Hiding by default would remove 71% of rankable products (7,442 → 2,165). Labelling keeps the "unknown ≠ safe" rule without emptying the leaderboards. |
| Palm oil `en:may-contain-palm-oil` (M0) | Treat as **unknown** | Treat as flagged | It isn't a confirmed presence, and calling it clean would break the "unknown ≠ safe" rule |
| Incremental loads | Full CSV snapshot each run + `row_hash` diff (upsert changed rows, soft-delete missing) | OFF daily delta JSON (CDC-style) | Deltas save only the download. The hash diff already avoids rewriting unchanged rows, and both exports are daily, so freshness is the same. Deltas carry no deletes, expire after 13 days and need their own JSON flattening because of the `nutriments` → `nutrition` migration. Deferred, with measurable revisit triggers (§12). |
| Categorising uncategorised products (stretch) | LLM labels created in a Claude Code session, stored as a reviewed dbt seed in git | Runtime API call in the pipeline; letting the LLM create categories | The Claude API is billed separately from the Pro subscription, so a runtime call breaks the zero-cost rule. It would also make runs non-deterministic and add a dependency plus a secret. A seed keeps the ETL reproducible and puts every AI label through a git review. New categories need a human because duplicates and one-product categories would break apples-to-apples. Cost: new products wait for the next session. |
| Numeric parsing | Bronze stores raw text; Silver uses `TRY_CAST` and counts failures (`numeric_cast_failures` gate) | Typed CSV read; casting during extract | A typed read crashes the whole run on one bad cell. Casting during extract throws away the evidence, so failures can't be counted later. Raw-text Bronze is also the medallion convention (Bronze = as received) and costs almost nothing at 1.9 MB. M0: 0 cast failures today, so the gate is a tripwire for future format changes. |
| Missing protein / kcal (M0: 15,140 of 26,471 India products) | Leave as N/A. Link to OFF so people can fill it in, and contribute values read from OFF's own label photos (989) back to OFF. | LLM + web search filling in values in our DB | A guessed number ranks a product and looks as trustworthy as a real one, which breaks "unknown ≠ safe". Web values can come from the wrong variant (flavour, pack, older recipe) or confuse per-serving with per-100 g. Each value needs its source found to review it. 7,833 name+brand lookups is tens of thousands of web calls, which is not free. Copying retailer or brand data into a database we publish may break their terms. Fixing data upstream means one source of truth, and the fix arrives in our next run. |
| Bronze snapshot date (M2) | The date of the newest `last_modified_t` in the dump | Run date; HTTP `Last-Modified`; file mtime | The same dump always gets the same name, whenever it's processed, so re-runs overwrite instead of duplicating. The name doesn't depend on headers or mtimes that get lost when a file is copied. Backfills replay an existing snapshot by name instead of re-extracting. Snapshots are **immutable**: a *different* dump (other sha256) with the same date is refused unless `--force`. Timestamps more than 1 day in the future are ignored for dating and counted (`rows_bad_modified_t`), so one bad value can't name a snapshot `2100-01-01`. Cost: an export generated just after midnight UTC would carry the previous day's date (OFF exports ~10:00 UTC). |
| Bronze contents (M2) | 26 OFF columns, original names, all raw text; provenance (source sha256, row counts, scope, schema version) in the Parquet's key-value metadata | Renaming or casting during extract; a sidecar manifest JSON | Bronze = as received, so Silver renames and casts in one place. The metadata travels with the file (into Release assets) and can't drift from a second file. No run timestamps in it, so a re-run is **byte-identical** (tested); run times belong in `etl_runs`. |
| CSV parse contract (M2) | Explicit all-text column list taken from the file's own header, `auto_detect = false`, plus a required-column check | DuckDB format sniffing | Sniffing depends on the sample it reads, and failed on a malformed line near the top. The header check turns OFF schema drift into a loud `SourceSchemaError` instead of silent NULL columns. |
| Malformed source lines (M2) | `store_rejects`, count **distinct lines across both passes**, fail if the reject log fills (50k field errors ≈ 240+ lines) | Abort on the first bad line; `ignore_errors` (silent drop); `null_padding` (shifted columns) | Found by a test during M2: DuckDB logs one reject per bad *field* and stops logging at its cap, so a naive count reported 30 bad lines as 5. The M2 review then found that a bad value in a kept column (e.g. invalid UTF-8 in `product_name`) is only rejected by pass 2, which reads all 26 columns, so rejects are now counted after both passes. The count is exact or the run fails. M0 had 0 bad lines in 4.9M. |
| Extract passes (M2) | Two streaming passes: whole-dump stats (rows, newest edit, rejects), then in-scope rows; gzip check + sha256 in a parallel thread (43 s, 788 MiB peak) | One pass with a window count or a list aggregate | The one-pass tricks either hold all 4.9M rows or hold every in-scope row in one value, so memory grows with country scope. The second pass costs ~20 s on a daily job. |
| Snapshot write (M2) | Write `<name>.tmp`, `fsync`, then `os.replace`; the temp file is removed on failure | Write in place | A crash mid-write leaves the previous good snapshot intact. Readers see the old file or the new one, never half of one. |
| Source integrity (M2) | Decompress the whole gzip in Python (raises on truncation), in parallel with DuckDB's pass 1 | Trust DuckDB; `gzip -t` as a separate step | Found by the M2 review: DuckDB read a gzip cut in half **without error** and wrote a half-size snapshot. A resumed `curl -C -` download makes truncation realistic. Running the check alongside pass 1 (zlib releases the GIL) made the whole extract faster than before (52 → 43 s), since the sha256 read was already needed. |
| Classification accuracy gate (M3) | Held-out precision ≥ **85%** for v1, measured on a blind-labelled golden set in CI | Keep 90% with a red build; score on all labels | Target was 90%. Method: labels drawn by stratified random sample (5 per category), labelled **blind** (name, brand and tags only, no prediction). Sets used to tune rules become `dev`; only a fresh `holdout` set counts. v1 dev went 87% → 99% after fixes, but the first holdout (v2) scored 86%, so v2 became dev too. The final v3 holdout scored **85.1% (97/114, 95% CI 78.5–91.6%)**. Three holdout/dev products were dropped once the sodium rule quarantined them (data invalid, so not classifiable; one had been classified correctly). Caveats: the sample is 5 per *predicted* category, so this is a macro average; weighted by real category sizes it is **84.5%**, just under the gate. Excluding the 8 labels marked ambiguous gives 89.6%. Labels were drafted by Claude (the same agent that wrote the rules), blind, with the sheets shuffled by hash; the user can audit `golden_categories.csv`. The gate also fails if any holdout product goes missing from Gold, if fewer than 100 are scored, or if more than 5 fall to 'Other', so it can't pass by measuring nothing. Rules level off here because OFF tags some products oddly (Marie biscuits as breakfast cereal). Scoring the tuned labels too would have shown 92.5%: grading our own homework. Raise it with M7's reviewed LLM labels. Cost: about 1 in 7 ranked products may sit in a neighbouring category. The UI already marks name-rule ones "auto-classified". **Re-run after the 42-shelf taxonomy (M3):** the v3 holdout was sampled 5 per *old* shelf and scored 84.2% once shelves split (e.g. Parle Kismis, a toffee, now lands on Chocolates), so v3 became dev. A fresh **v4 holdout (207 products, ~5 per shelf, drawn with a new hash salt, excluding products eyeballed while tuning, labelled blind) scored 88.4% (183/207, 95% CI 84.0–92.8%)**, 94.6% excluding 21 ambiguous labels; scored once, not tuned on. Known error classes left in v4: fried dal namkeen that OFF tags as pulses lands on Dal & Pulses; protein milk drinks split between Flavoured Milk and Ready-to-Drink Shakes; instant pasta tagged as a pasta dish lands on Ready-to-Eat. Timeline, stated plainly: v3 was retired **after** it scored 84.2% under the new shelves but **before** v4 was drawn; the reason was coverage (v3 had no products on 19 new shelves), not the score. Weighted by shelf size, v4 was 90.2%. **Then the second-AI review found real rule bugs**, some visible as v4 misses (the `lassi` exclude matching inside 'c*lassi*c dahi'; fried dal namkeen on Dal & Pulses; 'fruit and nuts supermix' on Nuts). Fixing them raised v4 to 90.8% raw / 91.8% weighted, but **that post-fix figure is not an unbiased estimate**: the honest headline stays **88.4%** until a fresh v5 holdout is drawn and scored once. A user spot-audit of ~30 v4 labels would further strengthen it, because the labeller also wrote the rules. **M6:** the mass-balance rule quarantined one v4 holdout product (Zero Maida Bread: its label sums to more than 105 g per 100 g), so it was removed like the M3 sodium cases; v4 is now 206 products. **Podium audit (M6):** after a user found idiyappam on Noodles and soya chunks on Flours, every shelf's top 10 under every sort was reviewed; the rule fixes raised dev 323 → 335/357 and v4 187 → 193/206 (93.7%), with no label getting worse. v4 had already been tuned on, so this is again **not** an unbiased number: the honest headline stays 88.4% until v5. |
| Tag normalisation (M3) | Lowercase + spaces → hyphens in Silver and in the seed (tested) | Exact string match | OFF leaves tags it doesn't recognise as typed (`en:Whey protein`, `en:Namkeen`). 2,624 India tag occurrences weren't canonical. Normalising recovered 83 tag matches. |
| Quarantine reasons (M3) | One reason per row, first by fixed precedence: `missing_barcode`, `duplicate_code`, `kcal_out_of_range`, `macro_out_of_range`, `protein_exceeds_energy`; raw row kept as JSON | A list of every failed rule | A single enumerated reason is easy to count and gate on (`rejected_records.reason` is one column). The payload keeps everything else for diagnosis. Row conservation (Bronze = products + rejects) is a dbt test. |
| Sodium range + float rounding (M3 review) | Sodium/salt > 100 g/100 g → quarantine (`macro_out_of_range`); the protein-energy rule compares values rounded to 6 dp | NULL + warning; raw float comparison | Review found 127 published products above 100 g sodium (mg typed as g, up to 753 million mg), 90 on leaderboards. Quarantining matches the other macros. In floating point `1.15 × 100 + 10` is 124.99999999999999, so a label exactly on the boundary was rejected; a test now covers it. |
| `row_hash` scope (M3 review) | Every published column except `source_modified_at` | All columns; nutrition only | OFF bumps the timestamp on edits that change nothing we show, which would rewrite unchanged rows daily. Image and name changes still must reach the app, so they stay in. M7's reformulation tracker will use a nutrition-only fingerprint. |
| Duplicate barcodes (M3) | Keep the row that passes the rules, then the newest edit; raw JSON breaks ties | Newest edit only | A newer but broken duplicate must not knock out a good one. The final tie-break means the choice never depends on scan order. |
| Out-of-range NOVA (M3) | NULL + `invalid_nova_group` warning | Pass it through | Postgres has `CHECK (nova_group between 1 and 4)`, so one bad value would crash the publish (M4). As NULL it becomes an *unknown* flag, never a clean one. |
| Rule tests (M3) | pytest builds ~55 hand-made Bronze rows and runs the **real** dbt project on them, with expected values written by hand, exact-boundary rows included; mutation-checked (breaking a threshold, the rounding or the dedupe order fails a test) | dbt native unit tests on mocked inputs | One end-to-end run also exercises seeds, joins and the data tests. dbt unit tests mock each model's inputs, so they would miss join and seed bugs. Cost: ~6 s per run. |
| Barcodes longer than 14 digits (M0: 60 rows) | Load with a `dq_warning` | Reject | They're findable by name. Rejecting would hide real products over a field we don't rank on. Length 12 (UPC-A) never occurs, because OFF stores it zero-padded to 13. |
| Product focus (M3) | Overall health: each shelf opens on its most health-relevant sort (protein ↓, fibre ↓, sugar ↑, sodium ↑) | Protein-first ranking everywhere | Protein means nothing on Honey, Jams or Juices, and the real health difference between instant noodles is sodium. Default sorts come from the measured within-shelf spread of each nutrient, not from opinion. Cost: four sort orders to implement and test in M6 instead of one. |
| Taxonomy granularity (M3) | 42 shelves: split Curd / Yogurt, Butter / Ghee, Chocolates / Sweets, Oats / Muesli, Peanut & Nut Butters / Spreads, Noodles / Pasta; added Buttermilk, Lassi, Nuts, Seeds, Dry Fruits, Makhana, Roasted Chana, Cakes & Bakery, Honey, Jams, Dal & Pulses, Soya Chunks, Flours & Atta (user-approved) | 23 combined shelves | Combined shelves were not apples-to-apples: dates (median 60 g sugar) vs. nuts (5.5 g), Greek yogurt vs. dahi, soya chunks (53 g protein) vs. atta (11 g). Rankable products 6,063 → 7,310. Cost: finer shelves create more neighbour-shelf mistakes, and the smallest are thin (Spreads 17, Butter 20, Roasted Chana 20). Spices, oils, tea/coffee, rice and pickles stay unranked: eaten in pinches or nutritionally uniform, so a per-100 g ranking would mislead. |
| Generic OFF tags (M3) | Map only specific tags (`en:almonds`, `en:dates`, `en:chia`, `en:fox-nuts`); name rules cover the rest | Map `en:nuts`, `en:seeds`, `en:dried-fruits` | Measured: `en:seeds` also tags rice, quinoa and chana dal; `en:nuts` tags groundnut chutney; `en:dried-fruits` tags banana chips and a multigrain cereal. Mapping specific tags also fixed three existing errors (cheese-flavoured peanuts and makhana had landed on Cheese). |
| Buttermilk and lassi (M3) | Own liquid shelves (caps 100 and 200 kcal/100 ml) with name overrides | Keep vetoing `en:buttermilks` / `en:yogurt-drinks` to Other | The veto existed to keep them off Milk, but two buttermilks still reached Milk through `en:milks`. A name override puts chaas on Buttermilk whatever OFF tags it, and excludes chaas *masala* (a spice) and buttermilk toffee. Generic `en:yogurt-drinks` (Yakult, yogurt shakes) still goes to Other. |
| Raw poha (M3) | Other (user decision) | Ready-to-Eat & Instant Mixes | `en:poha` products are raw rice flakes (~350 kcal, a staple like flour). Ranking them against instant upma or biryani mixes isn't apples-to-apples. Instant poha still reaches Ready-to-Eat via its name rule. |
| Implausible low sugar (M3) | Per-shelf sanity floor (`min_sugars_100g`: Honey 60, Jams 40, Dry Fruits 20); below it sugar is UNKNOWN + `implausible_low_sugar` | Trust the label; or reject the row | Ascending sorts float data errors to the top: the "lowest-sugar honey" was 0.9 g at 319 kcal. Rejecting would hide real products, and trusting would crown the error. Honey's floor is the Codex standard (fructose + glucose ≥ 60 g). Exemptions are per shelf (M3 review): a sugar-free claim explains a low-sugar jam but never a 0 g honey, and nuts explain a low-sugar dry-fruit mix but plain 'berry mix' at 8 g is still flagged. M3: 26 products flagged. The raw label value is still published (transparency); keeping it out of the top of a lowest-sugar list is the M6 query's job (§7 ordering rules), backed by the unknown flag. Cost: floors are hand-set per shelf, and a genuinely low-sugar honey would need a claim in its name to be trusted. |
| Shelf metadata in Supabase (M3) | `public.categories` (aisle, is_liquid, display_order, default_sort), published with products | Hard-code shelves in the web app | The seed stays the single source of truth; the web app can't drift from the pipeline's taxonomy, and a new shelf needs no frontend deploy. Read-only for `anon` like `products` (tested). |
| Fried dal namkeen (M3 review) | Fat cap on Dal & Pulses (`max_fat_100g` 10 → `fat_cap_category` Namkeen & Chips) | Drop `en:pulses`; name excludes | Fried moong dal carries raw dal's OFF tags but has ~20–35 g fat vs ~1 g; ranking it against raw lentils on protein breaks apples-to-apples. A physical property is a sturdier signal than names ("moong dal" names both). Same pattern as the liquid kcal cap. 27 products moved; raw dal keeps `en:pulses` coverage. |
| Short exclude words (M3 review) | Word boundaries on short excludes (`\blassi`, `\brice\b`, `\bpuri\b`) + a 'Classic Dahi' regression test | Plain substrings | 'lassi' matched inside 'c**lassi**c', so six 'classic dahi/curd' products fell off Curd; 'rice' matches 'price'. Same trap as the M0 note about regex substrings. |
| Load transport (M4) | psycopg `COPY` from DuckDB in 5,000-row batches into staging; timestamps leave DuckDB as UTC text | DuckDB `postgres` extension (`ATTACH`); row-by-row `INSERT` | COPY is Postgres's bulk path (real data: 26,218 rows staged in 0.6 s, no-op publish 0.6 s, whole run 12–14 s incl. dbt; loader peak RSS 106 MiB with DuckDB capped at `PACKCHECK_DUCKDB_MEMORY_LIMIT`), and psycopg is already a dependency. The extension is downloaded at runtime (a network dependency in CI) and hides the SQL that an interviewer would ask about. Batching keeps memory flat whatever the scope. |
| Idempotent publish (M4) | `last_seen_at` = snapshot date; upsert `WHERE` skips unchanged rows; categories diffed | `last_seen_at = now()`; delete + insert categories | Postgres MVCC writes a new row version (and index entries) on every UPDATE, even with identical values. Filtering makes a same-snapshot replay write nothing, proven by `xmin` in tests and `n_tup_upd = 0` on the real 26k rows. Cost: a new snapshot day still bumps `last_seen_at` on every present row (~26k narrow updates/day), the price of an exact "last seen" date. |
| Concurrency (M4) | Session advisory lock for the whole run | Workflow `concurrency` only | Two runs would `TRUNCATE` each other's staging rows. The lock protects the database whatever starts the run (cron, manual backfill, a laptop). It also lets the next run safely mark a crashed run's `running` row as `error`. |
| Gold failing dbt tests (M4) | Recorded as `dq_results.dbt_tests = fail`, run `failed_audit`, Gold never staged | Treat as `error`; ignore and load | A failing data test (e.g. the precision gate) is a data verdict like any audit gate, so it belongs on the Data Health page. An erroring/skipped model means Gold is stale or partial, so that is `error`. |
| Rollbacks (M4) | Publishing an older snapshot fails `snapshot_not_older` unless `--allow-older` | Always allow; always refuse | A backfill replays history for analysis or recovery. Accidentally replaying last week over today would silently revert fixes, so it must be deliberate. |
| Quarantine retention (M4) | `rejected_records` keeps the last 14 runs | Keep all | ~250 rejects × ~2 KB per daily run is ~180 MB/year against the 500 MB free tier. Two weeks is enough to diagnose; counts per run stay in `etl_runs.rows_rejected` forever. |
| Snapshot provenance (M4) | dbt model `silver_source_snapshot` reads the Bronze file's footer metadata; Load copies it into `etl_runs` | Load re-derives which file dbt used | The run log names the snapshot the data actually came from. A dbt test checks the footer's row count against the file, which catches a truncated or swapped file; an edit that keeps the row count would pass (`source_sha256` hashes the OFF dump, not the Bronze file). Bronze snapshots are written once by M2 and never edited, so a per-file hash is deferred. |
| Run outcome counts (M4, schema) | `etl_runs.rows_inserted`, `rows_updated` | Only `rows_published` / `rows_deactivated` | Makes idempotency visible on the Data Health page (a replay shows 0 / 0) and shows the daily churn (user-approved schema change). |
| Skip unchanged exports (M5, schema) | `HEAD` + `etl_runs.source_etag`; new status `skipped_unchanged` | An Actions cache marker; log-only | The DB is the single source of truth for "what is live", the skip shows on the Data Health page, and it still writes a row (keeps Supabase active). Compared with the last *published* run, so a failed export is retried. Measured: skip run 1.6 s vs 249 s for a full run. |
| Downloader (M5) | Standard library `urllib`: stream 1 MiB chunks to `.part`, check `Content-Length`, `fsync`, atomic rename; HEAD and GET each get 3 tries with 10/20 s backoff, plus a 20-min deadline for a trickling server | `curl` in the workflow; `requests` | Inside `pipeline.run`, a failed download is recorded as `error` in `etl_runs`. No new dependency. A short read can never become the file extract reads (tested with a server that hangs up mid-body). Cost: no resume; a retry restarts the 1.5 GB (fine on a fresh runner). |
| Bronze archive layout (M5) | One GitHub Release per month (`bronze-YYYY-MM`), assets never overwritten, uploaded even after a failed audit | One release per run; one release for everything | A release holds at most 1,000 assets, and a monthly release is easy to browse. Immutability matches M2. The failed day's snapshot is the evidence for diagnosing it. |
| Schema deploys (M5) | Every run applies `sql/schema.sql` (`--init-schema`), under the advisory lock; constraint changes are guarded so an unchanged schema takes no exclusive lock | A manual SQL step per change | The schema is idempotent (tested twice), so applying it each run keeps Supabase in step with `main` with no migration tool. Cost: only additive changes (`if not exists`, constraint re-creation) are safe this way; a destructive change would need a reviewed one-off script. |
| Runner secrets (M5) | `PACKCHECK_DB_URL` given to the one step that needs it; inputs passed via `env:` | Job-level `env`; `${{ inputs.x }}` in scripts | Least privilege: setup, archive and keepalive steps never see the DB. Splicing inputs into a script lets a crafted input run commands (GitHub's script-injection warning). Both are enforced by tests. |
| Visual direction (before M6) | "Masala Pop": loud Indian-packaging colour on a light ground, chunky type, stickers, data-drawn nutrient fingerprints | "Label Noir" (dark editorial serif); "Lab Report" (nutrition-label data journalism) | User's choice from three mockups built on real Paneer-shelf data. It is the most Indian and memorable, and a light ground reads better under bright shop lights than a dark one. Awwwards food winners lean on heavy WebGL and scored 6.6–7.6 on accessibility and speed, so the wow comes from type, colour and data instead, keeping Lighthouse ≥ 90. Cost: a loud palette needs discipline on dense screens (leaderboards, Data Health): white cards and ink text carry the data, colour stays for emphasis. |
| Mass balance (M6) | Quarantine when protein + fat + max(carbs, fibre) > 105 g per 100 g (`macro_sum_exceeds_100`) | Leave it; warning only | 100 g of food can't hold more than 100 g of macros, so the label is wrong and any ranking on it is wrong. Found while mocking the UI: a protein bar at 65 g protein + 63 g fibre would have topped its shelf. `max(carbs, fibre)` is the lenient reading because labels list carbs with or without fibre, and +5 g absorbs rounding. **M6 review reshape:** only protein + fat + carbs decide (> 105 g → quarantine, 34 products); when they fit and the fibre alone breaks the balance, the fibre becomes unknown with a `fibre_breaks_mass_balance` warning and the product stays (5 products: three edible oils with a bogus fibre value, the protein bar, a date bar). Quarantining the oils would have hidden real products and told scanners they weren't on OFF. |
| Sodium sanity floor (M6) | Per-shelf `min_sodium_mg_100g` (Noodles, Namkeen, Sauces, Butter 100 mg; Ready-to-Eat 50) with a name exemption; below it sodium is UNKNOWN + `implausible_low_sodium` | Trust the label; reject the row; one global floor | The same design as the sugar floor, for the same reason: ascending sorts float errors to the top (Wai Wai noodles, Haldiram bhujia, Heinz ketchup at 0 mg). Exemptions come from the real low-sodium lists and are kept narrow (M6 review): idiyappam, rice and shirataki noodles, spaghetti, vermicelli, vinegar, tomato purée, unsalted butter; 'whole wheat', 'millet', 'chana' and 'fruit' were dropped because they also excused salted products (tastemaker noodles, Chana Masala, salted jackfruit chips). Makhana has no floor because plain makhana really is ~0 mg. The label value is still published. Real data: 75 products flagged. Cost: a genuinely unsalted product without a telling name shows as "unverified" on sodium. |
| Frontend tests (M6) | Vitest (pure helpers) + Playwright on the real production build at phone width against a mocked Supabase, with an axe scan and the production CSP on every page + Lighthouse CI asserting ≥ 90 | Manual QA; tests against the live Supabase | Deterministic and offline, so CI never depends on live data and every edge case (N/A values, an implausible 0 mg sodium, an XSS-shaped product name, an API outage) is staged on purpose. axe caught 5 real issues during the build (aria on links, contrast, buttons inside an image, keyboard-unreachable scroll boxes, a missing heading) and a too-small tap target. User-approved dev dependencies. |
| Barcode scanning (M6) | Browser `BarcodeDetector` when it reads EAN/UPC (Android Chrome), else the `barcode-detector` ponyfill (zxing-wasm) loaded only on Scan, its WebAssembly self-hosted; typed digits always work | `html5-qrcode`; a third-party CDN for the decoder | `html5-qrcode`'s last release was April 2023; `barcode-detector` was released Nov 2026. Native first means zero download on most Indian phones; self-hosting keeps the CSP to our own origin. |
| Font + first paint (M6) | Self-host Bricolage Grotesque (latin, 77 KB, OFL) with preload; Home's hero as static HTML, kept identical to `home.js` by a test | Google Fonts CSS; a fully client-rendered page | Measured: Google Fonts + client rendering gave Performance 80–90 (About 65) and CLS 0.126; after the change 95–100 and CLS 0. Also removes a third-party request that would log every visitor's IP. Cost: two copies of the hero (guarded by `static-hero.test.js`). |
| Security headers (M6) | `_headers` with a strict CSP (own origin + `*.supabase.co`, the one inline script by hash, `wasm-unsafe-eval` for the decoder), camera only for this site; every browser test runs under it. `npm run build` ends with `scripts/check-bundle.mjs`, which decodes every JWT in `dist/` and fails unless its role is `anon`, and rejects `sb_secret_` keys and credentialed DB URLs | No CSP; a grep in CI only | The page renders volunteer-entered text, so a CSP is the backstop behind `esc()`; a mutation test proved the tests fail if the policy would block the site. The M6 review showed a fixed base64 substring misses most real service-role tokens and that CI only ever builds with a placeholder key, so the check decodes tokens and runs inside the build itself, including Cloudflare's build with the real key (a service-role build was shown to fail). `connect-src` allows any `*.supabase.co` project because `_headers` is static and the project ref is a deploy-time value; pinning it is a one-line change once the URL is final. Source maps are published on purpose (open-source repo). |
| Reject counts for anon (M6) | A definer-rights view exposing `run_id, reason, count` only | Grant anon read on `rejected_records`; copy counts into `dq_results` | The Data Health page needs the counts, but raw payloads (full OFF rows) stay private; a test proves anon can read the view and not the table. Supabase's advisor flags it as `security_definer_view`: expected and accepted. |
| Podium audit (M6, user feedback) | Review the top 10 of every shelf under all four sorts (~900 products), fix the *class* of each error with a rule, and re-diff every product's shelf before/after each change | Fix only the two reported products; trust the golden-set precision | A 93% classifier still puts a wrong product at #1 if the error sits where users look: a whey powder named "Cookies & Cream" ranked #1–#5 on Biscuits, a "Mango Ice Cream" protein powder #1 on Ice Cream, Masti Dahi *Tikki* #1 on Curd. Precision is an average; leaderboards are judged by their extremes, which is exactly where data errors concentrate. ~80 products were wrong; 550 moved in total (most were namkeen, popcorn and instant mixes sitting unranked in Other). Each rule change was checked by diffing all ~26k products, which caught overreach twice (the masala exclude dropped real Maggi Masala noodles; the bare word 'maggi' pulled Maggi ketchup onto Noodles). Cost: rules got longer; regressions are pinned by 15 new transform-test scenarios. |
| Manual overrides (M6) | `category_overrides.csv` (code, category, reason), applied last, `category_source = 'manual'` (schema CHECK gains the value) | Per-product regex; editing OFF ourselves; leave them wrong | Some OFF records are simply wrong (Mountain Dew tagged cheeses; whey named only by flavour). A regex that catches them would also catch good products. A reviewed list with a reason per row is auditable and small (~65 rows). Rules come first; an override is the last resort, and the label tells the UI it was human-checked. A typo'd barcode fails silently (one did), so `assert_overrides_match_a_product` warns on any override that matches no product. Contributing fixes back to OFF is M7. |
| Protein cap (M6) | `max_protein_100g` 50 on flavour-named shelves (Biscuits, Chocolates, Cakes, Ice Cream, Sweets) → Protein Powders | Per-barcode overrides only | The same "form beats category" idea as the fat and kcal caps: no biscuit reaches 50 g protein, but whey powders named after a flavour (~70 g) arrive weekly. Real data: 3 products, all powders; the highest real biscuit/cake is 33 g. Pasta is not capped (dal pasta really reaches 51 g). A Roasted Chana fat cap was tried and dropped: blind holdout labels put Chana Jor (27–30 g fat) on Roasted Chana, and no fat threshold separates fried chana from fried dal, so Haldiram's Chatpata Dal got an override instead. |
| Raw poha, papad, idiyappam (M6) | Raw poha and idiyappam → Other; **Papad becomes shelf 43** (Snacks aisle, sodium ↑, fat cap 10 g → Namkeen; aam papad → Sweets) | Papad on Breads; a Poha shelf | Papad isn't bread, and with 141 products (28 ranked) and sodium from 358 to 2,280 mg it is a real like-for-like comparison (user call). Raw poha and idiyappam are raw staples you cook at home, not ready meals or cereals, and are too few and too alike to rank. Packaged idiyappam is a raw rice staple you steam at home (user call): not instant noodles and not a ready meal, so it sits with raw poha. |
| Like-for-like pass (M6, user: "I don't want any category rank to be corrupt") | A second podium review asking only "is this the same KIND of product as its neighbours?"; products with no true peers go to Other (searchable, unranked) | Keep them ranked; split more shelves | A correct label can still corrupt a ranking: unsweetened cocoa (0 g sugar) "beat" Bournvita on Health Drink Mixes, vinegar (0 mg sodium) topped Sauces, sugar-free gum topped Sweets, defatted peanut-butter powder took #1–#5 on Peanut Butters. Moved: cocoa powders, Glucon-D/Enerzal/ORS, vinegar, tomato purée, gum and mints, plant-based curd/yogurt/cheese, chicken crisps, raw murmura, baking compound and choco chips, PB powders; ready-to-drink liquids on the powder shelf went to Juices / RTD Shakes. 158 products moved; four dev golden labels were relabelled to follow the decision (noted in the seed), and the blind holdout caught one wrong override of mine (Protinex is a powder), which was reverted. Juices & Drinks then mixed fruit juice with colas and energy drinks (diet colas led its lowest-sugar sort), so it was split: see the next row. |
| Juices vs Soft Drinks (M6, user call) | Split Juices & Drinks into **Juices** (fruit juice, fruit drinks, coconut water, nimbu pani, jaljeera) and **Soft Drinks** (colas, sodas, fizzy fruit drinks, energy drinks, kombucha); Soft Drinks' tags outrank juice tags, so Appy Fizz is a soft drink. Herbal 'juices' (aloe, amla, giloy, Diabic/Thyro), pre-workout, plain mineral/sparkling water → Other. Juices gets a 1.5 g sugar floor (exempt: lemon, nimbu, jaljeera, unsweetened/sugar-free claims) | One drinks shelf | Comparing Coke Zero with mango juice on sugar is correct but not like-for-like. 44 shelves now. The 20 golden labels on the old shelf were relabelled from the product **names** (not the classifier's answer), and all 20 classify correctly. Known gap: Soft Drinks can't take a sugar floor (diet colas really are 0 g), so a mislabelled regular cola (0 g sugar at 42 kcal) still needs a kcal-vs-macros consistency check. |
| Low-fat filter (M6) | A `low_fat` leaderboard filter at the EU claim limit (≤ 3 g / 100 g, ≤ 1.5 g / 100 ml), unknown fat hidden | Trust "low fat" on the label; a fat sort | Brands' own "Low Fat" claims vary (a "Paneer Low Fat" has 5 g); one legal threshold is comparable across brands. Unknown never passes (unknown ≠ safe). Filters keep the shelf's real rank order. |
| One ranking definition (M6 review) | `shelf_ranking(shelf, sort)` holds the ORDER BY once; `leaderboard()` and `product_rank()` both use it | Client-side rank from a capped list | The product page said "Not ranked" for anything past #100 on big shelves (Namkeen has 757). The server now returns the true rank and shelf size, and the rank can't disagree with the list. |
| Pack sizes of one product (after M6 launch) | Product families: same shelf + brand + identical nutrition per 100 g (≥ 5 of 7 known) + ≥ 75% name-word overlap after stripping sizes and packaging words; one representative ranked, the rest listed under it | Rank every barcode; group on name only; group on nutrition only | User spotted Khetika Makhana 100 g / 200 g / raw taking the whole podium. Measured: name-only grouping (388 groups) also merges recipe changes; nutrition-only merged Wonderland almonds with roasted cashews and Mother Dairy chocolate milk with cold coffee (copied labels on OFF). Requiring all signals gives 125 families / 292 products with no false merge in a review sample; 50% word overlap still merged Parle-G with Parle-G Gold, so the threshold is 75%. A reformulated recipe stays separate on purpose. Cost: pack sizes whose OFF labels differ slightly (one missing a value) stay separate; schema gains `family_id`, `family_size`, `is_family_rep` (user-approved). |
