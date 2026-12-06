#!/usr/bin/env bash
# Gold dataset -> GitHub Releases (M7a). Run after `python -m pipeline.publish_gold`.
#   scripts/gold_release.sh upload
# Every <data>/gold/<stem>.manifest.json is uploaded with its files to a monthly release
# (tag gold-YYYY-MM), and the newest one is also copied to the `gold-latest` release under
# fixed names, so https://github.com/<repo>/releases/download/gold-latest/packcheck_gold_india_latest.parquet
# always holds what the website serves.
# Unlike Bronze, assets ARE replaced (--clobber): Gold is derived, so re-running a snapshot with
# newer code legitimately changes it, and the manifest records which commit built it. Same code
# + same snapshot = byte-identical files, so a plain re-run changes nothing.
# Every file is checked against the manifest's sha256 before upload. Needs `gh` (contents: write).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
GOLD="${PACKCHECK_DATA_DIR:-$ROOT/data}/gold"
NAME_RE='^packcheck_gold_([a-z-]+)_([0-9]{4})-([0-9]{2})-[0-9]{2}\.manifest\.json$'
NOTES="PackCheck Gold dataset: Indian packaged foods, cleaned, shelved and health-flagged. \
Column dictionary: DATASET.md. Each <stem>.manifest.json lists row count, sha256 per file and \
provenance. Contains information from Open Food Facts, made available under the ODbL; derived \
databases must be shared alike."

ensure_release() {  # tag title
  if ! gh release view "$1" >/dev/null 2>&1; then
    gh release create "$1" --title "$2" --latest=false --notes "$NOTES" >/dev/null
  fi
}

sha_of() { (sha256sum "$1" 2>/dev/null || shasum -a 256 "$1") | cut -d' ' -f1; }

verify() {  # manifest: every listed file exists here with the recorded sha256
  local manifest="$1" name want
  while IFS=$'\t' read -r name want; do
    [[ -f "$GOLD/$name" ]] || { echo "::error::$name listed in $(basename "$manifest") is missing" >&2; return 1; }
    [[ "$(sha_of "$GOLD/$name")" == "$want" ]] || {
      echo "::error::$name does not match the sha256 in $(basename "$manifest")" >&2; return 1; }
  done < <(python3 -c 'import json,sys
for n, f in json.load(open(sys.argv[1]))["files"].items(): print(n, f["sha256"], sep="\t")' "$manifest")
}

upload() {
  shopt -s nullglob
  local manifests=("$GOLD"/*.manifest.json)
  [[ ${#manifests[@]} -gt 0 ]] || { echo "no Gold export to release"; return 0; }
  local m name stem tag scope newest="" newest_scope=""
  for m in "${manifests[@]}"; do
    name="$(basename "$m")"
    [[ "$name" =~ $NAME_RE ]] || { echo "not a Gold manifest name: $name" >&2; return 2; }
    scope="${BASH_REMATCH[1]}"
    tag="gold-${BASH_REMATCH[2]}-${BASH_REMATCH[3]}"
    stem="${name%.manifest.json}"
    verify "$m"
    ensure_release "$tag" "Gold dataset ${tag#gold-}"
    for f in "$stem.parquet" "$stem.csv.gz" "$name" DATASET.md; do
      gh release upload "$tag" "$GOLD/$f" --clobber >/dev/null
    done
    echo "released: $tag/$stem"
    # names sort by scope then date: the last one is the newest snapshot
    if [[ -z "$newest" || "$name" > "$(basename "$newest")" ]]; then newest="$m"; newest_scope="$scope"; fi
  done
  local tmp
  tmp="$(mktemp -d)"
  stem="$(basename "${newest%.manifest.json}")"
  cp "$GOLD/$stem.parquet" "$tmp/packcheck_gold_${newest_scope}_latest.parquet"
  cp "$GOLD/$stem.csv.gz" "$tmp/packcheck_gold_${newest_scope}_latest.csv.gz"
  cp "$newest" "$tmp/packcheck_gold_${newest_scope}_latest.manifest.json"
  cp "$GOLD/DATASET.md" "$tmp/DATASET.md"
  ensure_release gold-latest "Gold dataset (latest)"
  for f in "$tmp"/*; do gh release upload gold-latest "$f" --clobber >/dev/null; done
  rm -rf "$tmp"
  echo "released: gold-latest <- $stem"
}

case "${1:-}" in
  upload) upload ;;
  *) echo "usage: $0 upload" >&2; exit 2 ;;
esac
