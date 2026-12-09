# PackCheck — Quality Bar

The definition of "great" for every module. The reviewer AI grades each module against this file. A module is **done** only when every applicable box is ticked.

## 1. Reference formats (what we match)

| Area | Reference we copy | What we take from it |
|---|---|---|
| dbt project | **dbt Labs `jaffle-shop`** + dbt's "How we structure our dbt projects" guide | `sources.yml`; one `_<layer>__models.yml` per folder holding descriptions + tests; layer folders; `ref()`/`source()` only, no hard-coded table names; seeds for lookup data |
| Python package | Standard `src`-less package + `pyproject.toml` + `uv.lock` | Pinned, reproducible installs; `uv run` for every command |
| Module walkthrough | The format below (§4) | Same sections every time, so modules read consistently |
| Design decisions | `docs/DESIGN.md` §14 decision log | One row per non-obvious choice: Chosen / Over / Why |
| Web look & feel (M6) | **[Awwwards food & drink](https://www.awwwards.com/inspiration_search/food-drink/)** sites | Bold typography, generous whitespace, purposeful motion and micro-interactions, strong food imagery; the polish must not cost speed or accessibility |

## 2. Global criteria (every module)

| # | Criterion | Measurable as |
|---|---|---|
| G1 | **Correct** | All tests pass. Every rule the module implements from DESIGN.md has ≥ 1 test, including the edge case named there. |
| G2 | **Reproducible** | Runs from a fresh clone using only the commands in CLAUDE.md. Dependencies are pinned in `uv.lock` / `package-lock.json`. |
| G3 | **Idempotent** | Running it twice on the same input gives the same output and causes no duplicate side effects. |
| G4 | **Bounded** | Memory has an explicit cap (DuckDB `memory_limit` or streaming). Peak RSS is recorded for data modules. |
| G5 | **Safe** | No secrets, dumps or snapshots in git. `.gitignore` covers them. The service-role key never reaches `web/`. |
| G6 | **Honest data** | NULL is never coerced to 0 or "safe". Every rejected row has a reason. |
| G7 | **Readable** | Type hints. Functions ≲ 40 lines. Comments explain *why*, not *what*. `ruff` is clean. |
| G8 | **Documented** | CLAUDE.md Commands updated. A DESIGN.md decision-log row exists for each tradeoff. Milestone box ticked. |
| G9 | **Reviewed** | A second AI reviewed it against this file. All "important" findings are fixed or explicitly justified. |
| G10 | **Explained** | A walkthrough (§4) was delivered and the user understood the module before the next one started. |

## 3. Per-module acceptance criteria

| Module | Done when… |
|---|---|
| **M0 Spike** | The source format is decided with evidence: India row count, column null rates, top categories, extract runtime, peak memory and output size are written to `docs/spikes/m0-source-profile.md`. The decision log is updated. |
| **M1 Scaffold** | `uv sync`, `uv run pytest`, `uv run dbt build` (fixture), `ruff` all pass on an empty skeleton. `sql/schema.sql` applies twice without error. Taxonomy seeds cover every DESIGN §7 category. CI runs them on PR. |
| **M2 Extract** | India-only, column-projected Bronze Parquet with a dated name. Peak memory ≤ 2 GB. Re-running the same date overwrites, never duplicates. Row count is logged. |
| **M3 Transform** | Silver and Gold dbt models. Every DESIGN §6 rule is implemented and tested (dbt tests + unit tests). Reject reasons are enumerated. Tri-state flags are proven by tests with NULL inputs. **Classification precision ≥ 85% on a blind-labelled *held-out* golden set** of ≥ 100 products (checked in, enforced in CI; target 90%, lowered for v1 with evidence, see the decision log), and 0 liquid-category products above their kcal cap. |
| **M4 Load** | WAP: a staging load, audit gates from DESIGN §9, publish in one transaction. A failing gate leaves `products` untouched (tested). A re-run of the same snapshot is a no-op. `etl_runs` / `dq_results` written. |
| **M5 Schedule** | `etl.yml` runs green end-to-end on GitHub with secrets. The backfill input works. Failure produces a red run plus email. |
| **M6 Web** | Search (text, barcode, camera), leaderboard, comparator, Data Health page work on mobile width. "N/A" for missing values. Attribution and disclaimer present. Only the anon key is used. Deployed URL works. **Design:** a visual direction, benchmarked against 3+ Awwwards food & drink sites, approved by the user before the build. The finished UI holds up side-by-side with them, including products with a poor or missing photo. Mobile Lighthouse Performance ≥ 90 and Accessibility ≥ 90. Motion respects `prefers-reduced-motion`. |
| **M6b Installable app (PWA)** | The site installs to a phone home screen (Android "Install app", iPhone "Add to Home Screen") and opens full-screen with the PackCheck icon. A web app manifest (name, colours, 192/512 px icons incl. a maskable one, start URL) and a hand-written service worker, **no new dependency**. The app shell (HTML, JS, CSS, font, icons) is cached so the app opens offline and says it is offline instead of a browser error; product data is **never** cached by the service worker (always fresh from Supabase). A new deploy reaches users on their next visit without breaking an open tab. Works under the existing production CSP. Lighthouse Performance and Accessibility stay ≥ 90; browser tests prove installability fields, offline open and the update path. Zero cost (no app store). |
| **M7 Stretch** | Each stretch item is a separate module with its own criteria row added here first. |
| **M7a Publish Gold** | After every **published** run (never a failed audit, an error or an unchanged-export skip), the exact Gold rows that went live are released as Parquet + gzipped CSV on GitHub Releases (free), with a manifest (row count, sha256 per file, schema version, run id, git sha, snapshot provenance) and a data dictionary. ODbL licence and Open Food Facts attribution travel with every release. The column list is a versioned contract: changing it without bumping the schema version fails CI, and the dictionary is generated from the contract (tested in sync). Same input gives byte-identical files (a re-run republishes nothing new). Export is memory-bounded (DuckDB `COPY`, no pandas). A stable "latest" download link always points at what the website serves. |
| **M7c Finer shelves + LLM labels** | Shelves split **by use, never by healthiness** (user principle): broad families (biscuits, namkeen, sauces) are split by scoped refine rules applied last, so every earlier tag, rule, cap and override still works on the coarse shelf; no product rests on a family shelf (dbt test); each family has a catch-all rule. Protein powders carry a subtype (Whey, Plant, Casein, Yeast) from name rules, and search for a subtype opens that filter while the generic term shows all. Every refine rule's before/after shelf diff is reviewed on real data (rules overreach). Complete products left on "Other" by every tag and rule (`category_source = 'none'`; catch-all family shelves turned out empty, so there was nothing to relabel there; incomplete products are deferred to the M7d photo pass, since they can't be ranked anyway) get an LLM label from a closed shelf list, reviewed as a git diff (`llm_category_labels`, `category_source = 'llm'`, badged "AI-shelved"). Precision ≥ 85% on a **blind holdout relabelled for the new shelves**; LLM labels separately (revised 10 Dec 2026, user's idea): **every AI-shelved product in the top 20 of its shelf under any of the six sorts is reviewed one by one** after each labelling session (`llm_shelf_labels podium`), since leaderboards are judged by their top spots; and (revised 10 Dec 2026, user report: a rule-shelved "Ice Cream Drink" ranked 2nd on Ice Cream) **every product in any top 20, whatever placed it (tag, rule, override or LLM), is reviewed after any taxonomy or family change** (`llm_shelf_labels podium --all`), repeated until no product new to a podium is left unreviewed; no nameless product ranks; a blind holdout labelled by the user (`make_shelf_review`, scored by `make_shelf_review score`) is the independent check and is reported, not gated (first run: 73% raw, 94% after the user's shelf rulings, now dev); a label applies only while the name, brand and ingredients it was made from are unchanged (tested), and a product badged AI-shelved sits on exactly the LLM's shelf (dbt test), plus a podium audit (top 10 of every new shelf under every sort). Zero cost (labels made in a Claude Code session). |
| **M7d Label check** | DESIGN §12.1. **Accuracy is measured before anything ships:** a blind, hand-transcribed golden set of ≥ 100 label photos (≥ 20 known-wrong; holdout separate from prompt-tuning dev). On the holdout, the photo reader is ≥ 98% correct per value within label tolerance; mismatch detection has ≥ 95% precision and ≥ 90% recall; T3 marks ≤ 5% of known-good products suspect. **Trust:** a value is auto-corrected only when two independent readers agree (Claude + Robotoff where Robotoff read the photo, else two different Claude models reading blind; the second pair auto-accepts only if the holdout shows < 1% of corrected values agreed-but-wrong) and the corrected row passes every Silver rule (tested); T3 never changes a number (tested); a verdict applies only to the exact `values_hash` it was made for, so a changed OFF label is re-queued and never "corrected" by an old photo (tested). **Once per version:** re-running a session on unchanged products makes zero model calls. **Coverage:** after the backlog session, ≥ 95% of ranked products have a verdict and the rest are listed in a queue on the Data Health page. **Honest UI:** ✓ checked / corrected-from-photo (with a photo link) / not-ranked reason; the dataset contract bumps with a `label_photo` provenance. **Upstream:** only reviewed or two-reader corrections are sent to OFF, each logged, after OFF's edit rules are read and the user signs off; dry run by default. Zero cost unless the user approves API spend (scale path). |

## 4. Walkthrough format (delivered after every module)

1. **One-line analogy:** what this module is, in everyday terms.
2. **Picture:** an ASCII flow of the data/code path, with file and function names on the boxes.
3. **Code tour:** a table of `file:function` → what it does → analogy.
4. **Tradeoffs:** a table of Chosen / Alternative / Why / Cost of the choice.
5. **Proof:** commands run, plus key numbers or test results.
6. **Reviewer verdict:** what the second AI flagged and what was changed.
7. **Interview soundbite:** one sentence you could say about this module.
