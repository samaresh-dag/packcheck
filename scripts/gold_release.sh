#!/usr/bin/env bash
# Gold dataset -> GitHub Releases (M7a). Run after `python -m pipeline.publish_gold`.
#   scripts/gold_release.sh upload
# The ONE export in <data>/gold (publish_gold clears earlier ones, so a stale local export can
# never be released) goes to its monthly release (tag gold-YYYY-MM) and is copied to the
# `gold-latest` release under fixed names, so
# https://github.com/<repo>/releases/download/gold-latest/packcheck_gold_india_latest.parquet
# always holds what the website serves.
# Unlike Bronze, assets ARE replaced (--clobber): Gold is derived, so re-running a snapshot with
# newer code legitimately changes it, and the manifest records which commit built it. Same code
# + same snapshot = byte-identical files, so a plain re-run changes nothing.
# Every file is checked against the manifest's sha256 before anything is uploaded, and the
# manifest goes up LAST, so a reader never gets a manifest describing files not yet replaced.
# Needs `gh` (contents: write) and python3.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
GOLD="${PACKCHECK_DATA_DIR:-$ROOT/data}/gold"
NAME_RE='^packcheck_gold_([a-z+-]+)_([0-9]{4})-([0-9]{2})-[0-9]{2}\.manifest\.json$'
NOTES="PackCheck Gold dataset: Indian packaged foods, cleaned, shelved and health-flagged. \
Column dictionary: DATASET.md. Each <stem>.manifest.json lists row count, sha256 per file and \
provenance. Contains information from Open Food Facts under the ODbL (contents: DbCL); a \
derived database used publicly must also be offered under the ODbL. Product images linked \
by image_url are CC BY-SA 3.0 and not part of this database."

ensure_release() {  # tag title
  if ! gh release view "$1" >/dev/null 2>&1; then
    gh release create "$1" --title "$2" --latest=false --notes "$NOTES" >/dev/null
  fi
}

sha_of() { (sha256sum "$1" 2>/dev/null || shasum -a 256 "$1") | cut -d' ' -f1; }

verify() {  # manifest stem: exactly <stem>.parquet + <stem>.csv.gz, present, sha256 matching
  local manifest="$1" stem="$2" pairs name want
  # captured first, NOT read from <(...): a process substitution's failure is invisible to
  # set -e, so a truncated manifest used to verify nothing and upload anyway (M7a review)
  pairs="$(python3 -c 'import json,sys
for n, f in json.load(open(sys.argv[1]))["files"].items(): print(n, f["sha256"], sep="\t")' "$manifest")" || {
    echo "::error::cannot read $(basename "$manifest")" >&2; return 1; }
  [[ "$(cut -f1 <<<"$pairs" | sort | tr '\n' ' ')" == "$stem.csv.gz $stem.parquet " ]] || {
    echo "::error::$(basename "$manifest") must list exactly $stem.parquet and $stem.csv.gz" >&2; return 1; }
  while IFS=$'\t' read -r name want; do
    [[ -f "$GOLD/$name" ]] || { echo "::error::$name is missing" >&2; return 1; }
    [[ "$(sha_of "$GOLD/$name")" == "$want" ]] || {
      echo "::error::$name does not match the sha256 in $(basename "$manifest")" >&2; return 1; }
  done <<<"$pairs"
}

upload() {
  shopt -s nullglob
  local manifests=("$GOLD"/packcheck_gold_*.manifest.json)
  [[ ${#manifests[@]} -gt 0 ]] || { echo "no Gold export to release"; return 0; }
  [[ ${#manifests[@]} -eq 1 ]] || {
    echo "::error::${#manifests[@]} exports in $GOLD; release one run at a time" >&2; return 1; }
  local m="${manifests[0]}" name stem tag scope
  name="$(basename "$m")"
  [[ "$name" =~ $NAME_RE ]] || { echo "not a Gold manifest name: $name" >&2; return 2; }
  scope="${BASH_REMATCH[1]}"
  tag="gold-${BASH_REMATCH[2]}-${BASH_REMATCH[3]}"
  stem="${name%.manifest.json}"
  verify "$m" "$stem"

  ensure_release "$tag" "Gold dataset ${tag#gold-}"
  for f in "$stem.parquet" "$stem.csv.gz" DATASET.md "$name"; do  # manifest last
    gh release upload "$tag" "$GOLD/$f" --clobber >/dev/null
  done
  echo "released: $tag/$stem"

  local latest="packcheck_gold_${scope}_latest"
  TMP="$(mktemp -d)"  # global: the EXIT trap runs after this function's locals are gone
  trap 'rm -rf "${TMP:-}"' EXIT
  cp "$GOLD/$stem.parquet" "$TMP/$latest.parquet"
  cp "$GOLD/$stem.csv.gz" "$TMP/$latest.csv.gz"
  cp "$GOLD/DATASET.md" "$TMP/DATASET.md"
  cp "$m" "$TMP/$latest.manifest.json"
  ensure_release gold-latest "Gold dataset (latest)"
  for f in "$latest.parquet" "$latest.csv.gz" DATASET.md "$latest.manifest.json"; do
    gh release upload gold-latest "$TMP/$f" --clobber >/dev/null
  done
  echo "released: gold-latest <- $stem"
}

case "${1:-}" in
  upload) upload ;;
  *) echo "usage: $0 upload" >&2; exit 2 ;;
esac
