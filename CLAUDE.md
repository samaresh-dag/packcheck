# PackCheck — Indian Packaged Food Health Comparator

Compares Indian packaged foods **only within the same category** (milk vs. milk, never milk vs. paneer). It's about **overall health, not only protein**: every shelf opens on lowest calories first (`categories.default_sort = 'kcal_asc'`, user call 10 Dec 2026; users can switch to protein ↓, fibre ↓, sugar ↑, sodium ↑ or fat ↑), and every product gets tri-state red flags for sugar, sodium, saturated fat, trans fat, palm oil, ultra-processing and additives. Data comes from Open Food Facts.

**Full design (architecture, data rules, schema, DQ gates, decision log): [docs/DESIGN.md](docs/DESIGN.md).** Read it before changing the pipeline or the schema. After Milestone 1, `sql/schema.sql` is the schema source of truth.

## Why this project exists (this shapes every tradeoff)
1. **Primary:** a public portfolio piece for **Data Engineer roles at big tech**. Favour visible data-engineering rigour (correctness, idempotency, DQ gates, observability, tests, documented tradeoffs) in the pipeline (M0–M5). The **website (M6) is the public face** and must match the look and feel of [Awwwards food & drink sites](https://www.awwwards.com/inspiration_search/food-drink/), while staying fast on phones, accessible and free to host.
2. **Secondary:** daily use for me and a few friends. It may go public later (v2), so keep the schema clean, but build **no auth or user accounts** in v1.

## Non-negotiable product rules
1. **Apples-to-apples:** leaderboards rank within one `category` only. `aisle` is for navigation only.
2. **Unknown ≠ safe:** red flags are tri-state. A NULL input puts the flag in `unknown_flags[]`, never treats it as clean. Missing protein or kcal sets `is_incomplete = true`: the product stays searchable but is excluded from leaderboards and badged in the UI. Show missing values as "N/A", never 0.
3. **Never publish a bad load:** use Write-Audit-Publish (staging → audit gates → one atomic publish). The last good data stays live when an audit fails.
4. **Zero cost:** stay on free tiers (GitHub Actions, Supabase Free, Cloudflare Pages).

## Stack (locked)
| Layer | Choice |
|---|---|
| Source | Open Food Facts **CSV export** (~1.5 GB gz, decided in M0), streamed by DuckDB, filtered to India (~26.5k rows) |
| Extract / Load | Python 3.12 (`pipeline/`) |
| Transform + DQ tests | dbt-duckdb (`transform/`), Bronze → Silver → Gold |
| Bronze snapshots | Parquet as GitHub Release assets |
| Serving DB | Supabase Postgres: FTS (`tsvector`) + `pg_trgm`, GIN indexes, RLS public read |
| Orchestration | GitHub Actions: `etl.yml` (daily cron ~12:00 UTC + manual backfill), `ci.yml` (PRs) |
| Frontend | Vite + vanilla JS (`web/`), camera barcode scanning, Cloudflare Pages |

## Pipeline at a glance
```text
OFF export ─► Extract (India filter) ─► BRONZE parquet (dated, immutable)
                                              │
                         SILVER: types, units, dedupe ──► quarantine (reason)
                                              │
                         GOLD: taxonomy, metrics, red/unknown flags
                                              │
                         products_staging ─► AUDIT GATES ─fail─► abort, keep live data
                                              │ pass
                         PUBLISH (1 txn) ─► products ─► web
                         every run ─► etl_runs + dq_results ─► Data Health page
```

## Repo layout
```text
PackCheck/
├── .github/workflows/         # ci.yml (lint, pytest + postgres:17, dbt build on every PR/push); etl.yml (daily production run, M5)
├── pipeline/                  # Python package: config.py, download.py, extract.py (Bronze), load.py (WAP gates + publish), run.py (orchestrator), publish_gold.py (M7a dataset export)
├── transform/                 # dbt project: seeds/ (taxonomy + golden labels), models/{silver,gold}, macros/, tests/
├── tests/                     # pytest; fixtures/off_sample.tsv (979 real OFF rows: edge cases + golden set), sql/ (role shim)
├── scripts/                   # make_fixture.py, test_db.sh, dbt.sh, bronze_release.sh, gold_release.sh
├── spike/                     # M0 profiling (kept as evidence)
├── sql/schema.sql             # serving schema, source of truth
├── docs/                      # DESIGN.md, QUALITY_BAR.md, DATASET.md (generated column dictionary), spikes/
├── pyproject.toml + uv.lock   # pinned Python deps (Python 3.12)
└── web/                       # M6: Vite + vanilla JS (src/views/*), tests/{unit,e2e}, public/_headers (CSP)
```

## Commands
Keep these current as modules land.
- Install: `uv sync`
- Download source (1.5 GB): `mkdir -p data/raw && curl -L --fail -C - -o data/raw/off_products.csv.gz https://static.openfoodfacts.org/data/en.openfoodfacts.org.products.csv.gz`
- Lint: `uv run ruff check . && uv run ruff format --check .`
- Local Postgres for schema tests: `eval "$(scripts/test_db.sh start)"` (stop: `scripts/test_db.sh stop`)
- Test: `uv run pytest` (schema tests skip locally without `PACKCHECK_TEST_DB_URL`; they're mandatory in CI)
- dbt: `scripts/dbt.sh build` (Silver/Gold read the newest `data/bronze/*.parquet`, so run the extract first; backfill: `PACKCHECK_BRONZE_PATH=data/bronze/<file> scripts/dbt.sh build`). After adding a column to a seed CSV: `scripts/dbt.sh seed --full-refresh --select <seed>` (dbt otherwise reloads into the old table shape); if dbt then reports a stale column count, add `--no-partial-parse` once
- Extract Bronze (M2): `uv run python -m pipeline.extract` → `data/bronze/india_raw_<date>.parquet` (~45 s, < 1 GB RAM; `--force` replaces a same-date snapshot from a different dump)
- Rebuild fixture: `uv run python -m scripts.make_fixture`
- Daily run as CI does it (M5): `PACKCHECK_DB_URL=... uv run python -m pipeline.run --init-schema --download` (HEAD first: `skipped_unchanged` if the export is the last published one and no pipeline code changed since; `--force` downloads anyway)
- Bronze archive (M5): `scripts/bronze_release.sh upload` / `scripts/bronze_release.sh download india_raw_<date>.parquet` (GitHub Releases `bronze-YYYY-MM`; needs `gh` auth)
- Production (M5): Actions → etl → Run workflow (inputs: `snapshot` for a backfill, `allow_older`, `accept_row_delta`, `force`). One-time setup: repository secret `PACKCHECK_DB_URL` = Supabase **Session pooler** URI (port 5432; the direct URL is IPv6-only)
- Full run (M4): `PACKCHECK_DB_URL=<postgres url> uv run python -m pipeline.run` (extract → dbt → Write-Audit-Publish; `--init-schema` applies `sql/schema.sql` first; exit 1 unless published). Backfill: `--snapshot data/bronze/<file>`; replaying an older snapshot than live needs `--allow-older`; a genuine >20% row change needs `--accept-row-delta`. Local DB: `eval "$(scripts/test_db.sh start)"`, create a database, then load `tests/sql/supabase_roles.sql` into it once
- Gold dataset (M7a): `uv run python -m pipeline.publish_gold` (exports the last built warehouse to `data/gold/`: Parquet + CSV.gz + manifest + DATASET.md); `scripts/gold_release.sh upload` (GitHub Releases `gold-YYYY-MM` + `gold-latest`; etl.yml does both after every published run). Column change: edit `COLUMNS`, bump `SCHEMA_VERSION` + record its fingerprint, then `uv run python -m pipeline.publish_gold --dictionary`. A failed release after a successful publish: re-run etl with `snapshot` = the live snapshot file
- Label review page (M7d golden set): `uv run python -m scripts.make_label_review --serve`, then open http://localhost:8765. The first run samples 100 products into `scripts/label_review/sample.csv` (commit it; later runs reuse it) and reads photo details from OFF (~2 s per product, cached in `data/label_review/cache/`). The page is blind (no OFF values), autosaves in the browser, and **Export CSV** gives `label_check_golden.csv`
- LLM shelf labels (M7c): `uv run python -m scripts.llm_shelf_labels queue --out <dir>` exports products on Other that no rule places (batches of 250 lines); label them in a session as `code,category` lines (a leaf shelf or `Other`), then `uv run python -m scripts.llm_shelf_labels merge <files...>` writes `transform/seeds/llm_category_labels.csv` (later files win), then `scripts/dbt.sh seed --select llm_category_labels` and `scripts/dbt.sh build`. A label applies only while the product's name, brand and ingredients hash to its `input_md5`. After every labelling session: `uv run python -m scripts.llm_shelf_labels podium --out <file>` lists AI-shelved products in any shelf's top 20 under any sort; review each one (the M7c gate). After any taxonomy or family change: `uv run python -m scripts.llm_shelf_labels podium --all --out <file>` lists every product in any top 20 whatever placed it (source in the last column); review them, fix, and re-run until no newcomer is left
- LLM shelf-label holdout (M7c): `uv run python -m scripts.make_shelf_review --serve`, then open http://localhost:8766. 140 products drawn once into `scripts/shelf_review/sample.csv` (commit it); blind (no LLM pick shown); **Export CSV** gives `shelf_golden.csv`; score it with `uv run python -m scripts.make_shelf_review score shelf_golden.csv` (exit 1 below 85% precision)
- M0 spike: `uv run spike/profile_off.py`
- Web (M6, Node 24 from `web/.nvmrc`; on this Mac use `PATH=/opt/homebrew/opt/node@24/bin:$PATH`): `cd web && npm ci`
  - Dev server: `VITE_SUPABASE_URL=https://<ref>.supabase.co VITE_SUPABASE_KEY=<anon/publishable key> npm run dev`
  - Tests: `npm test` (Vitest) · `npm run e2e` (Playwright, phone width, mocked Supabase, axe, production CSP) · `npm run build && npm run lhci` (Lighthouse ≥ 90)
  - App icons (M6b PWA): `node scripts/make-icons.mjs` after changing `public/favicon.svg` (PNGs are committed). The service worker is `src/sw.js`, filled in at build by the plugin in `vite.config.js`; browser tests run with it blocked except `tests/e2e/pwa.spec.js`
  - Read API it calls (in `sql/schema.sql`): `search_products`, `leaderboard`, views `shelf_health`, `reject_reason_counts`; tests: `tests/test_api.py`

## Data gotchas (details in DESIGN.md §6)
- OFF `sodium_100g` is in **grams**. Store `sodium_mg_100g` (× 1000, or `salt_100g × 400`).
- kcal fallback chain: `energy-kcal_100g` → `energy-kj_100g / 4.184` → `energy_100g / 4.184`.
- Liquid categories use the per-100 ml thresholds. OFF still names those fields `_100g`.
- Gold ranks on plain per-100 g values (`protein_100g`, `fiber_100g`; per 100 ml for drinks). There is no per-kcal ratio column.
- Taxonomy matches use `categories.match_priority` for tags and `category_name_rules.rule_priority` for name rules (the most specific tag wins, e.g. Flavoured Milk beats Milk). OFF tags are normalised first (lowercase, spaces → hyphens), and seed tags must be stored that way (tested).
- Wrong shelf? Fix the *class* with a rule in `category_name_rules.csv` (then diff every product's shelf before/after: rules overreach). Use `category_overrides.csv` (code, category, reason → `category_source = 'manual'`) only when OFF's data is wrong in a way no rule can safely catch. Re-audit the top 10 of every shelf under every sort after taxonomy changes: precision is an average, leaderboards are judged by their extremes.
- Golden set: `transform/seeds/golden_categories.csv`. Label **blind** (no prediction visible). Once a label set has been used to tune rules it's `dev`, and only `holdout` counts toward the precision gate.
- Duplicate product rows? Fix the *class* in `gold_product_families.sql` (then diff every family before/after). Add a row to `transform/seeds/family_links.csv` (code, same_as, reason) only when OFF's data defeats every safe rule (name typo plus conflicting values).
- Hard-reject rules need an absolute tolerance so 0-kcal products with trace protein aren't dropped.

## Milestones (do them in order; each ends with tests passing and Commands updated)
- [x] **M0 Spike:** confirm the source format and schema, India row count, null rates and runner runtime. Record the results in the DESIGN.md decision log.
- [x] **M1 Scaffold:** repo layout, `sql/schema.sql`, taxonomy seeds, fixture file, `ci.yml`.
- [x] **M2 Extract:** India filter → dated Bronze Parquet, memory-bounded.
- [x] **M3 Transform:** dbt Silver/Gold models, quarantine, flags, plus dbt tests and pytest unit tests (kJ salvage, sodium g→mg, liquid vs. solid thresholds, unknown flags, taxonomy priority).
- [x] **M4 Load:** WAP: staging → audit gates → atomic publish, soft deletes, `etl_runs` / `dq_results`. Idempotent re-runs.
- [x] **M5 Schedule:** `etl.yml` with secrets, cron, and a backfill input.
- [x] **M6 Web:** search/scan, leaderboard, comparator, **Data Health page**, "help fill this in on OFF" link on incomplete products, OFF attribution plus disclaimer. Design bar: Awwwards food & drink level (study the references, propose a visual direction for approval before building; ask before adding any animation/UI library). Deploy to Cloudflare Pages.
- [ ] **M6b Installable app (PWA):** manifest, icons, offline app shell, install button; zero cost, no store listing.
- [ ] **M7 Stretch:** ~~SCD2 reformulation tracker~~ (dropped, user call) → M7a publish the Gold dataset (done) → M7c finer shelves + LLM category labels → M7d label check: verify every product's numbers once against its label photo, correct with evidence and contribute fixes back to OFF (DESIGN.md §12.1). OFF delta incremental loads are deferred (decision log).

## Working rules for Claude
- **One module at a time.** For each module: check [docs/QUALITY_BAR.md](docs/QUALITY_BAR.md) → build → tests → **second-AI review** (reviewer subagent grades against QUALITY_BAR) → fix → walkthrough in the QUALITY_BAR §4 format → **stop and wait** for the user before starting the next module.
- **Explain visually and by analogy:** diagrams and tables first, analogies over abstract prose. The user must be able to defend every line in an interview.
- **Visual-first:** when proposing a plan, explaining data flow or walking through complex logic, lead with a diagram, then brief bullets tied to its steps.
  - Terminal: ASCII flowcharts and compact Markdown tables.
  - Docs / Markdown files: Mermaid (```` ```mermaid ````) so diagrams render in VS Code and GitHub.
- **Pre-approved dependencies:** Python: `duckdb`, `dbt-duckdb`, `psycopg[binary]`, `pyarrow`, `pytest`, `ruff`. Web: `vite`, `@supabase/supabase-js`, one barcode-scanning library (check that it's still maintained before choosing). **Ask before adding anything else** or changing the schema.
- **Secrets:** never commit `.env`, service-role keys or DB URLs. The service role is used only in GitHub Actions secrets. The frontend gets the anon key only.
- **Data files:** never commit OFF dumps or snapshots. Only the small test fixture goes in git.
- **Memory-bounded ETL:** never load the full OFF dump into memory. Use column projection (Parquet) or line-by-line streaming (JSONL).
- **Tradeoffs:** when making a non-obvious choice, add a row to the DESIGN.md decision log (interviewers read it).
- **Style:** Python with type hints, formatted and linted with `ruff`. SQL in lowercase snake_case. One dbt model per file.
