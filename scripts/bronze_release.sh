#!/usr/bin/env bash
# Bronze snapshots <-> GitHub Release assets (DESIGN §5: free, no extra account).
#   scripts/bronze_release.sh prefetch [days]      # recent snapshots -> data/bronze (default 3)
#   scripts/bronze_release.sh upload               # archive every data/bronze/*_raw_*.parquet
#   scripts/bronze_release.sh download <file>      # fetch one snapshot for a backfill
# One release per month (tag bronze-YYYY-MM): a release holds at most 1,000 assets, and a
# month is easy to browse. Assets are never overwritten: a snapshot is immutable (M2).
# A runner starts with an empty disk, so extract's same-date guard (M2) would see nothing:
# `prefetch` puts the last few days' archived snapshots back first, so a different dump with
# an already-archived date is refused BEFORE it can publish. `upload` then compares with the
# archived file: same bytes, or the same snapshot by content (source sha256, columns, rows),
# since another DuckDB version writes the same rows in other bytes. Anything else is a conflict.
# Needs `gh` with GH_TOKEN (contents: write).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BRONZE="${PACKCHECK_DATA_DIR:-$ROOT/data}/bronze"
NAME_RE='^[a-z0-9_-]+_raw_([0-9]{4})-([0-9]{2})-[0-9]{2}\.parquet$'

tag_for() {  # india_raw_2026-11-29.parquet -> bronze-2026-11
  [[ "$1" =~ $NAME_RE ]] || { echo "not a Bronze snapshot name: $1" >&2; return 2; }
  echo "bronze-${BASH_REMATCH[1]}-${BASH_REMATCH[2]}"
}

upload() {
  shopt -s nullglob
  local files=("$BRONZE"/*_raw_*.parquet)
  [[ ${#files[@]} -gt 0 ]] || { echo "no Bronze snapshot to archive"; return 0; }
  local f name tag
  for f in "${files[@]}"; do
    name="$(basename "$f")"
    tag="$(tag_for "$name")"
    if ! gh release view "$tag" >/dev/null 2>&1; then
      gh release create "$tag" --title "Bronze snapshots ${tag#bronze-}" --latest=false \
        --notes "Immutable India Bronze snapshots (raw OFF rows, Parquet). Provenance (OFF sha256, row counts) is in each file's key-value metadata. ODbL: data from Open Food Facts." >/dev/null
    fi
    # grep reads everything (no -q): an early exit would SIGPIPE gh under pipefail
    if gh release view "$tag" --json assets -q '.assets[].name' | grep -xF "$name" >/dev/null; then
      same_as_archived "$tag" "$name" "$f"
    else
      gh release upload "$tag" "$f"
      echo "archived: $tag/$name"
    fi
  done
}

same_as_archived() {  # tag name local-file: fail loudly unless the archive holds this snapshot
  local tmp
  tmp="$(mktemp -d)"
  gh release download "$1" --pattern "$2" --dir "$tmp"
  if cmp -s "$tmp/$2" "$3"; then
    echo "already archived: $1/$2 (identical)"
  elif uv run --project "$ROOT" python "$ROOT/scripts/same_bronze.py" "$tmp/$2" "$3"; then
    echo "already archived: $1/$2 (same source and rows, other file bytes; archived copy kept)"
  else
    rm -rf "$tmp"
    echo "::error::$1/$2 is archived with DIFFERENT contents (a different dump, or a broken" \
      "upload). The Release copy is what backfills replay. Inspect both; delete the asset to" \
      "re-archive." >&2
    return 1
  fi
  rm -rf "$tmp"
}

prefetch() {
  local days="${1:-3}" i d tag
  mkdir -p "$BRONZE"
  for ((i = 0; i < days; i++)); do
    d="$(date -u -d "-$i day" +%F 2>/dev/null || date -u -v-"$i"d +%F)"  # GNU, then BSD date
    tag="bronze-${d:0:7}"
    # quiet when nothing is archived for that day (the normal case for today)
    gh release download "$tag" --pattern "*_raw_${d}.parquet" --dir "$BRONZE" --skip-existing \
      >/dev/null 2>&1 && echo "prefetched snapshot(s) dated $d" || true
  done
}

download() {
  local name="${1:?usage: $0 download <snapshot file name>}"
  local tag
  tag="$(tag_for "$name")"
  mkdir -p "$BRONZE"
  gh release download "$tag" --pattern "$name" --dir "$BRONZE" --clobber
  [[ -s "$BRONZE/$name" ]] || { echo "snapshot $name not found in release $tag" >&2; return 1; }
  echo "$BRONZE/$name"
}

case "${1:-}" in
  upload) upload ;;
  prefetch) shift; prefetch "$@" ;;
  download) shift; download "$@" ;;
  *) echo "usage: $0 prefetch [days] | upload | download <snapshot file name>" >&2; exit 2 ;;
esac
