#!/usr/bin/env bash
# Run dbt from anywhere with the right project/profile dirs and a writable DuckDB path.
# Usage: scripts/dbt.sh build | test | seed | docs generate ...   (any dbt args)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export PACKCHECK_DUCKDB_PATH="${PACKCHECK_DUCKDB_PATH:-$ROOT/data/packcheck.duckdb}"
mkdir -p "$(dirname "$PACKCHECK_DUCKDB_PATH")"
cd "$ROOT"
exec uv run dbt "$@" --project-dir transform --profiles-dir transform
