#!/usr/bin/env bash
# Run dbt from anywhere with the right project/profile dirs and a writable DuckDB path.
# Usage: scripts/dbt.sh build | test | seed | docs generate ...   (any dbt args)
# Env: PACKCHECK_DUCKDB_PATH (warehouse file), PACKCHECK_BRONZE_PATH (snapshot to transform)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export PACKCHECK_DUCKDB_PATH="${PACKCHECK_DUCKDB_PATH:-$ROOT/data/packcheck.duckdb}"
mkdir -p "$(dirname "$PACKCHECK_DUCKDB_PATH")"
# Bronze input for the silver models: the newest snapshot, unless one is named explicitly
# (backfill: PACKCHECK_BRONZE_PATH=data/bronze/india_raw_2026-11-29.parquet scripts/dbt.sh build).
if [[ -z "${PACKCHECK_BRONZE_PATH:-}" ]]; then
  # sort by the date after "_raw_", not the whole name (scope prefixes would sort first)
  latest="$(for f in "${PACKCHECK_DATA_DIR:-$ROOT/data}"/bronze/*_raw_*.parquet; do
    [[ -e "$f" ]] && printf '%s\t%s\n' "${f##*_raw_}" "$f"
  done | sort | tail -n 1 | cut -f2- || true)"
  export PACKCHECK_BRONZE_PATH="${latest:-$ROOT/data/bronze/MISSING-run-pipeline.extract-first.parquet}"
fi
cd "$ROOT"
exec uv run dbt "$@" --project-dir transform --profiles-dir transform
