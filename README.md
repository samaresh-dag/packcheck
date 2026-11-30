# PackCheck

**Compare Indian packaged foods apples-to-apples (milk vs. milk, never milk vs. paneer), with honest red flags.**

PackCheck is a data-engineering portfolio project. A twice-weekly pipeline streams the full Open Food Facts export (~4.9M products), keeps the Indian subset (~26.5k), cleans it, classifies it and scores it. A loaded dataset is published only if it passes automated data-quality gates.

```mermaid
flowchart LR
  A[OFF CSV export<br/>4.9M rows] --> B[(Bronze<br/>India snapshot)]
  B --> C[Silver<br/>dbt: types, units, rejects]
  C --> D[Gold<br/>dbt: taxonomy, flags]
  D --> E{Audit gates}
  E -->|pass| F[(Supabase<br/>serving)]
  E -->|fail| G[Keep last good data]
  F --> H[Web app]
```

**Stack:** Python 3.12 · DuckDB · dbt · Postgres (Supabase) · GitHub Actions · Vite

**Status:** M0 (source profiling) and M1 (scaffold) done. See [CLAUDE.md](CLAUDE.md) for the milestones, [docs/DESIGN.md](docs/DESIGN.md) for the architecture and decision log, and [docs/spikes/m0-source-profile.md](docs/spikes/m0-source-profile.md) for the data profile.

**Quickstart**
```bash
uv sync
eval "$(scripts/test_db.sh start)"   # local Postgres 17 for schema tests
uv run pytest
scripts/dbt.sh build
```

Data © Open Food Facts contributors, [ODbL](https://opendatacommons.org/licenses/odbl/1-0/). Not medical or nutrition advice.
