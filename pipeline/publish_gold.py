"""M7a: export the Gold dataset that just went live, as files anyone can download.

After a run PUBLISHES (never a failed audit, an error or an unchanged-export skip), the same
Gold rows the website now serves are written as Parquet + gzipped CSV, with a manifest and a
data dictionary; `scripts/gold_release.sh` uploads them to GitHub Releases (DESIGN §14).

The column list below is a versioned CONTRACT: downstream users' code depends on it. Changing it
means bumping SCHEMA_VERSION (semver: removing/renaming/retyping a column is MAJOR, adding one is
MINOR) and recording the new fingerprint; a test fails otherwise. docs/DATASET.md is generated
from the same list (`--dictionary`), and a test keeps it in sync.

Usage:
  uv run python -m pipeline.publish_gold [--warehouse data/packcheck.duckdb] [--out data/gold]
  uv run python -m pipeline.publish_gold --dictionary      # rewrite docs/DATASET.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from pipeline.config import ROOT, load_settings

log = logging.getLogger(__name__)

DATASET = "packcheck-gold"
SCHEMA_VERSION = "1.1.0"  # 1.1.0 (M7c): + subtype, appended (minor: nothing moved)
# sha256 of the contract (see fingerprint()), one entry per released schema version. A column
# change without a new version + fingerprint here fails tests/test_publish_gold.py.
CONTRACT_FINGERPRINTS = {
    "1.0.0": "c77309b374e8693552db7c8cd13cf43daa9ffbe263f54478fcd9fbd8602bfa8f",
    "1.1.0": "19c6b1887b71283757a940f21068d501e7953b8f34802c2e3f72cc71c4f58376",
}
LICENSE = "ODbL-1.0"
ATTRIBUTION = (
    "Contains information from Open Food Facts (https://world.openfoodfacts.org), made available "
    "under the Open Database License (ODbL, https://opendatacommons.org/licenses/odbl/1-0/); "
    "individual contents are under the Database Contents License (DbCL). Product images linked "
    "by image_url are Open Food Facts contributions under CC BY-SA 3.0 and are not part of this "
    "database. Cleaned, categorised and flagged by PackCheck. A derived database you use "
    "publicly must also be offered under the ODbL."
)
DICTIONARY_DOC = ROOT / "docs" / "DATASET.md"


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # DuckDB type as written to Parquet
    description: str
    expr: str | None = None  # SQL over gold.gold_products (default: the column of that name)

    @property
    def select(self) -> str:
        return f"cast({self.expr or self.name} as {self.type}) as {self.name}"


# Order is part of the contract (CSV readers often go by position).
COLUMNS: tuple[Column, ...] = (
    Column("code", "VARCHAR", "Barcode (EAN/UPC digits as text; leading zeros kept). Unique."),
    Column("name", "VARCHAR", "Product name from Open Food Facts ('Unnamed product' if none)."),
    Column("brand", "VARCHAR", "Brand(s) as listed on Open Food Facts, comma-separated."),
    Column("aisle", "VARCHAR", "Navigation group (Dairy, Snacks, ...). Never used for ranking."),
    Column(
        "category",
        "VARCHAR",
        "PackCheck shelf. Products are only comparable within one category; 'Other' is unranked.",
    ),
    Column(
        "category_source",
        "VARCHAR",
        "How the shelf was chosen: off_tag | name_rule | manual | cap_reroute | llm | none.",
    ),
    Column(
        "is_liquid", "BOOLEAN", "Liquid shelf: nutrient values are per 100 ml instead of per 100 g."
    ),
    Column("countries", "VARCHAR[]", "Open Food Facts country tags (e.g. en:india)."),
    Column("kcal_100g", "DOUBLE", "Energy, kcal per 100 g/ml. NULL = not on the label (never 0)."),
    Column("protein_100g", "DOUBLE", "Protein, g per 100 g/ml."),
    Column("carbs_100g", "DOUBLE", "Carbohydrates, g per 100 g/ml."),
    Column("fat_100g", "DOUBLE", "Fat, g per 100 g/ml."),
    Column("fiber_100g", "DOUBLE", "Fibre, g per 100 g/ml (NULL when it breaks the mass balance)."),
    Column("sugars_100g", "DOUBLE", "Sugars, g per 100 g/ml."),
    Column("sodium_mg_100g", "DOUBLE", "Sodium in MILLIGRAMS per 100 g/ml (OFF stores grams)."),
    Column("sat_fat_100g", "DOUBLE", "Saturated fat, g per 100 g/ml."),
    Column("trans_fat_100g", "DOUBLE", "Trans fat, g per 100 g/ml."),
    Column(
        "additives_n", "INTEGER", "Number of additives Open Food Facts found in the ingredients."
    ),
    Column("nova_group", "INTEGER", "NOVA processing group 1-4 (4 = ultra-processed)."),
    Column("red_flags", "VARCHAR[]", "Health flags whose input is known and over the threshold."),
    Column(
        "unknown_flags",
        "VARCHAR[]",
        "Flags that could not be checked (input missing or implausible). Unknown is NOT safe.",
    ),
    Column("good_flags", "VARCHAR[]", "Positive badges (e.g. high fibre)."),
    Column(
        "dq_warnings",
        "VARCHAR[]",
        "Data-quality warnings on the label (e.g. implausible_low_sugar).",
    ),
    Column("serving_size", "VARCHAR", "Serving size as written on the label."),
    Column(
        "serving_quantity_g", "DOUBLE", "Serving size in g/ml when Open Food Facts could parse it."
    ),
    Column(
        "image_url", "VARCHAR", "Front image on Open Food Facts (CC BY-SA, uploaded by volunteers)."
    ),
    Column("ingredients_text", "VARCHAR", "Ingredient list as entered on Open Food Facts."),
    Column("is_incomplete", "BOOLEAN", "Protein or kcal missing: searchable but never ranked."),
    Column("data_source", "VARCHAR", "Always 'openfoodfacts'."),
    Column(
        "source_modified_at",
        "TIMESTAMP WITH TIME ZONE",
        "Last edit of the product on Open Food Facts.",
    ),
    Column(
        "family_id",
        "VARCHAR",
        "Pack sizes / label versions of one product share a family (smallest barcode).",
    ),
    Column("family_size", "INTEGER", "Barcodes in the family."),
    Column("is_family_rep", "BOOLEAN", "The one barcode of the family that leaderboards rank."),
    Column(
        "off_url",
        "VARCHAR",
        "This product on Open Food Facts (attribution; fix wrong data there).",
        "'https://world.openfoodfacts.org/product/' || code",
    ),
    Column(
        "snapshot_date",
        "DATE",
        "Date of the Open Food Facts export this row came from.",
        "{snapshot_date}",
    ),
    # 1.1.0 (M7c): appended at the end, so positional readers of 1.0.0 files keep working
    Column(
        "subtype",
        "VARCHAR",
        "Finer type within the shelf (Protein Powders: Whey, Plant, Casein, Yeast); NULL = unknown.",
    ),
)
LIST_COLUMNS = tuple(c.name for c in COLUMNS if c.type.endswith("[]"))
# Gold columns deliberately NOT published. Every Gold column must be in COLUMNS or here, so a
# new Gold column fails a test until someone decides whether it is part of the contract.
INTERNAL_COLUMNS = frozenset({"row_hash"})  # change detection for the publish upsert only


def fingerprint(columns: tuple[Column, ...] = COLUMNS) -> str:
    """Names, types and order: what a downstream reader's code depends on."""
    return hashlib.sha256("\n".join(f"{c.name}:{c.type}" for c in columns).encode()).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    rows = con.sql(
        "select snapshot_date, source_sha256, countries, rows_in_scope from silver.silver_source_snapshot"
    ).fetchall()
    if not rows:
        raise RuntimeError("warehouse has no silver_source_snapshot row: run dbt build first")
    row = rows[0]
    return {
        "snapshot_date": row[0].isoformat(),
        "off_export_sha256": row[1],
        "countries": row[2],
        "rows_in_scope": row[3],
    }


def file_stem(snapshot: dict[str, Any]) -> str:
    """'en:india' + 2026-12-05 -> packcheck_gold_india_2026-12-05. Several countries are sorted
    and joined with '+' (india+united-states), so the stem doesn't depend on config order and
    splits back into tags (a hyphen is part of a tag)."""
    tags = sorted(t.strip().split(":", 1)[1] for t in str(snapshot["countries"]).split(","))
    return f"packcheck_gold_{'+'.join(tags)}_{snapshot['snapshot_date']}"


def _sql_path(p: Path) -> str:
    """A path as a SQL string literal (COPY takes no bind parameters): quotes doubled."""
    return "'" + str(p).replace("'", "''") + "'"


def export(
    warehouse: Path, out_dir: Path, *, run_id: str | None = None, git_sha: str | None = None
) -> dict[str, Any]:
    """Write <stem>.parquet, <stem>.csv.gz, <stem>.manifest.json and DATASET.md into out_dir.

    Same warehouse in -> byte-identical data files out, on any machine: one thread (fixed row
    groups), rows ordered by barcode, timestamps written in UTC (M7a review: the CSV followed
    the host's time zone), no clock time in any data file. Earlier exports in out_dir are
    removed first, so the release script can only ever upload THIS run. Returns the manifest.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("packcheck_gold_*"):
        old.unlink()
    con = duckdb.connect(
        str(warehouse),
        read_only=True,
        config={
            "TimeZone": "UTC",
            "threads": 1,
            "memory_limit": load_settings().duckdb_memory_limit,
        },
    )
    try:
        snap = _snapshot(con)
        nulls = " or ".join(f"{c} is null" for c in LIST_COLUMNS)
        if con.sql(f"select count(*) from gold.gold_products where {nulls}").fetchall()[0][0]:
            raise RuntimeError("a list column is NULL: the CSV would confuse it with an empty list")
        stem = file_stem(snap)
        cols = ", ".join(
            c.select.replace("{snapshot_date}", f"date '{snap['snapshot_date']}'") for c in COLUMNS
        )
        query = f"select {cols} from gold.gold_products order by code"
        # CSV has no list type: lists become 'a|b', an empty list an empty cell (never NULL:
        # checked above). Values are flag enums and country slugs, so '|' can't occur in one.
        csv_cols = ", ".join(
            f"array_to_string({c.name}, '|') as {c.name}" if c.name in LIST_COLUMNS else c.name
            for c in COLUMNS
        )
        parquet = out_dir / f"{stem}.parquet"
        csv = out_dir / f"{stem}.csv.gz"
        con.execute(f"copy ({query}) to {_sql_path(parquet)} (format parquet, compression zstd)")
        con.execute(
            f"copy (select {csv_cols} from ({query})) to {_sql_path(csv)}"
            " (format csv, header, compression gzip)"
        )
        rows = con.sql(f"select count(*) from {_sql_path(parquet)}").fetchall()[0][0]
        gold_rows = con.sql("select count(*) from gold.gold_products").fetchall()[0][0]
    finally:
        con.close()
    if rows != gold_rows:
        raise RuntimeError(f"exported {rows} rows but Gold has {gold_rows}")
    manifest = {
        "dataset": DATASET,
        "schema_version": SCHEMA_VERSION,
        "contract_fingerprint": fingerprint(),
        "rows": rows,
        "snapshot": snap,
        "files": {
            p.name: {"sha256": sha256_file(p), "bytes": p.stat().st_size} for p in (parquet, csv)
        },
        "columns": [{"name": c.name, "type": c.type} for c in COLUMNS],
        "run_id": run_id,
        "git_sha": git_sha,
        "license": LICENSE,
        "attribution": ATTRIBUTION,
    }
    (out_dir / f"{stem}.manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (out_dir / "DATASET.md").write_text(dictionary_markdown())
    log.info("exported %s rows to %s (%s)", rows, out_dir, stem)
    return manifest


def dictionary_markdown() -> str:
    """docs/DATASET.md: generated, never edited by hand."""
    rows = "\n".join(f"| `{c.name}` | {c.type} | {c.description} |" for c in COLUMNS)
    return f"""<!-- Generated by `uv run python -m pipeline.publish_gold --dictionary`. Do not edit. -->
# PackCheck Gold dataset

Indian packaged foods from Open Food Facts, cleaned, put on comparable shelves and flagged for
health by the PackCheck pipeline. One file per published run, on
[GitHub Releases](https://github.com/samaresh-dag/packcheck/releases) (tags `gold-YYYY-MM`;
the `gold-latest` release always holds what the website serves).

- **Files:** `<stem>.parquet` (typed, lists kept as lists), `<stem>.csv.gz` (lists joined with
  `|`, an empty list is an empty cell; timestamps in UTC), `<stem>.manifest.json` (row count,
  sha256 of each file, schema version, run id, git sha, Open Food Facts export sha256). Check a
  download with `sha256sum`. In `gold-latest` the same files are named `..._latest.*`; the
  manifest inside still lists them under their dated names (its `snapshot_date` says which).
- **Versions:** each monthly release's `DATASET.md` describes the newest schema in it; every
  manifest carries the `schema_version` its files follow.
- **Schema version:** {SCHEMA_VERSION} (semver: a removed, renamed or retyped column bumps the
  major version; an added column bumps the minor version).
- **Rows:** one per barcode, ordered by `code`. Compare products only within one `category`.
- **Missing is not zero:** a NULL nutrient (an empty cell in the CSV) means the label doesn't
  say. Flags in `unknown_flags` could not be checked, which is not the same as passing.
- **Licence:** {LICENSE}. {ATTRIBUTION}

| Column | Type | Meaning |
|---|---|---|
{rows}
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--warehouse", type=Path, help="DuckDB warehouse (default: settings)")
    parser.add_argument("--out", type=Path, help="output directory (default: <data dir>/gold)")
    parser.add_argument("--run-id", help="etl_runs.run_id of the published run")
    parser.add_argument("--git-sha", help="commit that built the data")
    parser.add_argument(
        "--dictionary", action="store_true", help="rewrite docs/DATASET.md and exit"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.dictionary:
        DICTIONARY_DOC.write_text(dictionary_markdown())
        return 0
    settings = load_settings()
    manifest = export(
        args.warehouse or settings.warehouse,
        args.out or settings.data_dir / "gold",
        run_id=args.run_id,
        git_sha=args.git_sha,
    )
    print(json.dumps({"rows": manifest["rows"], "files": list(manifest["files"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
