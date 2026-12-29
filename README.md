# PackCheck

[![ci](https://github.com/samaresh-dag/packcheck/actions/workflows/ci.yml/badge.svg)](https://github.com/samaresh-dag/packcheck/actions/workflows/ci.yml)
[![etl](https://github.com/samaresh-dag/packcheck/actions/workflows/etl.yml/badge.svg)](https://github.com/samaresh-dag/packcheck/actions/workflows/etl.yml)

**Compare Indian packaged foods apples-to-apples (milk vs. milk, never milk vs. paneer), with honest red flags.**

**[Open the live app →](https://packcheck-9vj.pages.dev)** · [Data Health page](https://packcheck-9vj.pages.dev/#/health) · [Download the dataset](https://github.com/samaresh-dag/packcheck/releases/tag/gold-latest) · [Design doc and decision log](docs/DESIGN.md)

<p>
  <img src="docs/img/home.png" width="32%" alt="Home: search, scan and the featured shelf">
  <img src="docs/img/shelf.png" width="32%" alt="The Paneer shelf ranked by lowest calories">
  <img src="docs/img/health.png" width="32%" alt="Data Health: the latest run and its audit gates">
</p>

PackCheck is a data-engineering portfolio project. Every day a pipeline streams the full Open Food Facts export, keeps the Indian products, cleans, classifies and flags them, and publishes only if every audit gate passes. If one fails, the last good data stays live.

```mermaid
flowchart LR
  A[OFF CSV export<br/>~5M rows] --> B[(Bronze<br/>India snapshot)]
  B --> C[Silver<br/>dbt: types, units, rejects]
  C --> D[Gold<br/>dbt: taxonomy, flags]
  D --> E{Audit gates}
  E -->|pass| F[(Supabase<br/>serving)]
  E -->|fail| G[Keep last good data]
  F --> H[Web app]
```

| December 2026 | |
|---|---|
| Indian products live | 26,822 on 58 ranked shelves (plus Other) |
| Quarantined, each with a reason | 327 |
| Audit gates before each publish | 12 |
| Full run | 180 s on a free GitHub runner |
| Shelf classifier on a blind-labelled holdout | 88.5% correct (192 of 217; the gate blocks below 85%) |
| Running cost | 0: free tiers only |

**What to look at**
- **Write-Audit-Publish** with one atomic publish, and re-runs that write nothing: [pipeline/load.py](pipeline/load.py)
- **Rejects and red flags where "unknown" is never "safe"**: [transform/models](transform/models)
- **Why each choice was made, and what it cost**: [the decision log](docs/DESIGN.md#14-decision-log)

**Stack:** Python 3.12 · DuckDB · dbt · Postgres (Supabase) · GitHub Actions · Vite

## Quickstart

Needs [uv](https://docs.astral.sh/uv/). This runs the real pipeline on the ~980-row sample in the repo, with no data download and no account:

```bash
uv sync
uv run python -m pipeline.extract --source tests/fixtures/off_sample.tsv
scripts/dbt.sh build
```

Tests: `uv run pytest`. The database tests are skipped unless Postgres 17 is running: `eval "$(scripts/test_db.sh start)"` (set `PG_BIN` if it isn't the Homebrew one). The full pipeline and the web app: see [CLAUDE.md](CLAUDE.md#commands).

## Data

Data © Open Food Facts contributors, [ODbL](https://opendatacommons.org/licenses/odbl/1-0/). Not medical or nutrition advice.
