# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb==1.5.6"]
# ///
"""M0 spike: profile the Open Food Facts India subset before we build anything.

Answers DESIGN.md §4 with evidence:
  - Can we extract India rows from the OFF CSV export within a small, fixed memory budget?
  - How many India products are there, and how complete are the fields we rely on?
  - Which OFF categories dominate (input for the taxonomy seed)?

Why CSV: see the "Candidates tried" section of docs/spikes/m0-source-profile.md.

Prereq: curl -L --fail -C - -o data/raw/off_products.csv.gz \
          https://static.openfoodfacts.org/data/en.openfoodfacts.org.products.csv.gz
Run:     uv run spike/profile_off.py
Writes:  data/spike/india_sample.parquet (gitignored), docs/spikes/m0-source-profile.md
"""

from __future__ import annotations

import gzip
import hashlib
import resource
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "data" / "raw" / "off_products.csv.gz"
OUT_PARQUET = ROOT / "data" / "spike" / "india_sample.parquet"
OUT_REPORT = ROOT / "docs" / "spikes" / "m0-source-profile.md"
MEMORY_LIMIT = "2GB"  # QUALITY_BAR G4: prove the extract fits a small, fixed budget
KCAL = "coalesce(kcal_100g, kj_100g / 4.184, energy_kj_generic_100g / 4.184)"

# The OFF export is tab-separated with NO quoting. We read every cell as text.
# DuckDB would silently NULL-pad short rows here rather than reject them, so
# malformed rows are found by an independent field-count check (find_malformed).
CSV_OPTS = "delim = '\\t', quote = '', escape = '', header = true, all_varchar = true"

# Only these of the CSV's ~210 columns are kept (OFF column name -> our name).
KEEP = {
    "code": "code",
    "product_name": "product_name",
    "generic_name": "generic_name",
    "brands": "brands",
    "categories_tags": "categories_tags",
    "countries_tags": "countries_tags",
    "ingredients_text": "ingredients_text",
    "ingredients_analysis_tags": "ingredients_analysis_tags",
    "additives_n": "additives_n",
    "nova_group": "nova_group",
    "serving_size": "serving_size",
    "serving_quantity": "serving_quantity",
    "image_url": "image_url",
    "last_modified_t": "last_modified_t",
    "energy-kcal_100g": "kcal_100g",
    "energy-kj_100g": "kj_100g",
    "energy_100g": "energy_kj_generic_100g",
    "proteins_100g": "protein_100g",
    "carbohydrates_100g": "carbs_100g",
    "fat_100g": "fat_100g",
    "sugars_100g": "sugars_100g",
    "sodium_100g": "sodium_g_100g",
    "salt_100g": "salt_100g",
    "saturated-fat_100g": "sat_fat_100g",
    "trans-fat_100g": "trans_fat_100g",
}
NUMERIC = {v for v in KEEP.values() if v.endswith("_100g")} | {
    "additives_n",
    "nova_group",
    "serving_quantity",
}

# Static evidence from the source comparison done on 2026-11-29 (HTTP HEAD + one DuckDB attempt).
CANDIDATES = [
    (
        "HF Parquet `hf://datasets/openfoodfacts/product-database/food.parquet`",
        "7,737 MB",
        (
            "Nested `nutriments` list. A remote DuckDB scan **failed with HTTP 429 Too Many Requests**; "
            "the first attempt ran >10 min before being killed."
        ),
    ),
    (
        "JSONL `static.openfoodfacts.org/data/openfoodfacts-products.jsonl.gz`",
        "13,829 MB",
        "Nested. 9x the CSV size for the same products.",
    ),
    (
        "**CSV `static.openfoodfacts.org/data/en.openfoodfacts.org.products.csv.gz`**",
        "1,546 MB",
        "Flat, one column per nutrient, has `image_url`. **Chosen.**",
    ),
    (
        "Delta JSON `static.openfoodfacts.org/data/delta/`",
        "small, daily",
        "Reserved for M7 incremental loads.",
    ),
]


def q(con: duckdb.DuckDBPyConnection, sql: str) -> list[tuple]:
    return con.sql(sql).fetchall()


def scalar(con: duckdb.DuckDBPyConnection, sql: str) -> int:
    return con.sql(sql).fetchone()[0]


def source_fingerprint() -> tuple[str, str]:
    """sha256 + mtime of the exact dump profiled, so the report is reproducible (G2)."""
    digest = hashlib.sha256()
    with SOURCE.open("rb") as fh:
        for chunk in iter(lambda: fh.read(8 << 20), b""):
            digest.update(chunk)
    mtime = datetime.fromtimestamp(SOURCE.stat().st_mtime, UTC).strftime(
        "%Y-%m-%d %H:%M UTC"
    )
    return digest.hexdigest(), mtime


def find_malformed(con: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    """Count raw lines whose tab count != the header's; store their codes in `malformed`.

    Plain-Python byte streaming, deliberately independent of DuckDB's CSV parser
    (which NULL-pads short rows silently). Memory stays flat: one line at a time.
    Returns (data_rows, malformed_rows).
    """
    rows, bad = 0, []
    with gzip.open(SOURCE, "rb") as fh:
        expected = next(fh).count(b"\t") + 1
        for line in fh:
            rows += 1
            if line.rstrip(b"\n").count(b"\t") + 1 != expected:
                bad.append(line.split(b"\t", 1)[0].decode("utf-8", "replace"))
    con.sql("CREATE TABLE malformed (code VARCHAR)")
    if bad:
        con.executemany("INSERT INTO malformed VALUES (?)", [(c,) for c in bad])
    return rows, len(bad)


def extract_india(con: duckdb.DuckDBPyConnection) -> float:
    """Stream the gzipped TSV, keep well-formed India rows + needed columns, write Parquet.

    TRY_CAST turns garbage like "12g" into NULL (later: 'incomplete') instead of one bad
    cell crashing a 5M-row run. Returns seconds.
    """
    cols = ",\n        ".join(
        f'TRY_CAST("{src}" AS DOUBLE) AS {dst}'
        if dst in NUMERIC
        else f'"{src}" AS {dst}'
        for src, dst in KEEP.items()
    )
    start = time.perf_counter()
    con.sql(f"""
      COPY (
        SELECT {cols}
        FROM read_csv('{SOURCE}', {CSV_OPTS})
        WHERE list_contains(string_split(countries_tags, ','), 'en:india')
          AND code NOT IN (SELECT code FROM malformed)
      ) TO '{OUT_PARQUET}' (FORMAT parquet, COMPRESSION zstd)
    """)
    return time.perf_counter() - start


def peak_rss_mib() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return (
        rss / 2**20 if sys.platform == "darwin" else rss / 2**10
    )  # bytes on macOS, KiB on Linux


def null_rates(con: duckdb.DuckDBPyConnection) -> list[tuple[str, int, float]]:
    """% missing per field we depend on. Empty strings count as missing."""
    checks = {
        **{
            c: f"nullif(trim({c}), '') IS NULL"
            for c in (
                "product_name",
                "brands",
                "categories_tags",
                "ingredients_text",
                "image_url",
            )
        },
        **{
            c: f"{c} IS NULL" for c in ("nova_group", "additives_n", "serving_quantity")
        },
        **{
            c: f"{c} IS NULL"
            for c in sorted(v for v in KEEP.values() if v.endswith("_100g"))
        },
        "kcal after kJ salvage": f"{KCAL} IS NULL",
        "sodium after salt fallback": "coalesce(sodium_g_100g, salt_100g / 2.5) IS NULL",
        "INCOMPLETE (protein or kcal missing)": f"protein_100g IS NULL OR {KCAL} IS NULL",
    }
    total = scalar(con, "SELECT count(*) FROM india")
    return [
        (
            label,
            n := scalar(con, f"SELECT count(*) FROM india WHERE {cond}"),
            100 * n / total,
        )
        for label, cond in checks.items()
    ]


def rule_impact(con: duckdb.DuckDBPyConnection) -> list[tuple[str, int]]:
    """How many rows would DESIGN §6.2 rules touch? Checks the thresholds are sane."""
    rules = {
        "reject: macro < 0 or > 100 g": (
            "least(protein_100g, carbs_100g, fat_100g, sugars_100g, sat_fat_100g) < 0 OR "
            "greatest(protein_100g, carbs_100g, fat_100g, sugars_100g, sat_fat_100g) > 100"
        ),
        "reject: kcal < 0 or > 950": f"{KCAL} < 0 OR {KCAL} > 950",
        "reject: 4*protein > 1.15*kcal + 10": f"4 * protein_100g > 1.15 * {KCAL} + 10",
        "(old rule, no +10 tolerance)": f"4 * protein_100g > 1.15 * {KCAL}",
        "warn: sugars > carbs + 1": "sugars_100g > carbs_100g + 1",
        "warn: sat_fat > fat + 0.5": "sat_fat_100g > fat_100g + 0.5",
        "sodium and salt both present but disagree (> 0.01 g)": (
            "abs(salt_100g / 2.5 - sodium_g_100g) > 0.01"
        ),
    }
    return [
        (k, scalar(con, f"SELECT count(*) FROM india WHERE {v}"))
        for k, v in rules.items()
    ]


def coverage_funnel(con: duckdb.DuckDBPyConnection) -> list[tuple[str, int]]:
    """Each stage is a strict subset of the one above (monotonic funnel)."""
    complete = f"protein_100g IS NOT NULL AND {KCAL} IS NOT NULL"
    categorised = "nullif(trim(categories_tags), '') IS NOT NULL"
    palm_known = (
        "regexp_matches(ingredients_analysis_tags, 'en:palm-oil(,|$)|en:palm-oil-free')"
    )
    # additives_n: DESIGN §6.3 also says "unknown when no ingredients"; today 0 rows have
    # additives_n without ingredients, so IS NOT NULL is equivalent. M3 implements both.
    all_known = (
        "sugars_100g IS NOT NULL AND coalesce(sodium_g_100g, salt_100g) IS NOT NULL "
        "AND sat_fat_100g IS NOT NULL AND trans_fat_100g IS NOT NULL "
        f"AND nova_group IS NOT NULL AND additives_n IS NOT NULL AND {palm_known}"
    )
    stages = {
        "1. India products": "true",
        "2. complete (protein + kcal)": complete,
        "3. …and has OFF categories (rankable today)": f"{complete} AND {categorised}",
        "4. …and all 7 red-flag inputs known": f"{complete} AND {categorised} AND {all_known}",
    }
    return [
        (k, scalar(con, f"SELECT count(*) FROM india WHERE {v}"))
        for k, v in stages.items()
    ]


def gather(con: duckdb.DuckDBPyConnection) -> dict:
    """Run every measurement. Order matters: malformed codes must exist before extraction."""
    m: dict = {}
    m["sha256"], m["mtime"] = source_fingerprint()
    m["source_rows"], m["malformed"] = find_malformed(con)
    m["extract_s"] = extract_india(con)
    m["peak_mib"] = peak_rss_mib()
    con.sql(f"CREATE VIEW india AS SELECT * FROM '{OUT_PARQUET}'")
    m["india"] = scalar(con, "SELECT count(*) FROM india")
    m["india_only"] = scalar(
        con, "SELECT count(*) FROM india WHERE countries_tags = 'en:india'"
    )
    m["prefix_890"] = scalar(con, "SELECT count(*) FROM india WHERE code LIKE '890%'")
    m["dup_codes"] = scalar(con, "SELECT count(*) - count(DISTINCT code) FROM india")
    m["code_lengths"] = q(
        con,
        """
      SELECT CASE WHEN len IN (8, 12, 13, 14) THEN len::VARCHAR ELSE 'other (' || len || ')' END,
             count(*) FROM (SELECT length(regexp_replace(code, '[^0-9]', '', 'g')) AS len FROM india)
      GROUP BY 1 ORDER BY 2 DESC""",
    )
    m["palm"] = q(
        con,
        """
      SELECT tag, count(*) FROM (SELECT unnest(string_split(ingredients_analysis_tags, ',')) tag FROM india)
      WHERE tag LIKE '%palm%' GROUP BY 1 ORDER BY 2 DESC""",
    )
    m["top_cats"] = q(
        con,
        """
      SELECT tag, count(*) n FROM (SELECT unnest(string_split(categories_tags, ',')) tag FROM india)
      WHERE tag <> '' GROUP BY 1 ORDER BY n DESC LIMIT 60""",
    )
    m["funnel"], m["nulls"], m["rules"] = (
        coverage_funnel(con),
        null_rates(con),
        rule_impact(con),
    )
    m["size_mb"] = OUT_PARQUET.stat().st_size / 1e6
    return m


def table(headers: list[str], rows: list[tuple]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def fmt(rows: list[tuple]) -> list[tuple[str, str]]:
    return [(a, f"{b:,}") for a, b in rows]


def render(m: dict) -> str:
    return f"""# M0 Spike — Open Food Facts India profile

_Generated by `spike/profile_off.py` on {time.strftime("%Y-%m-%d")}._
_Source: OFF CSV export, downloaded {m["mtime"]}, sha256 `{m["sha256"][:16]}…`._

## Candidates tried (2026-11-29)

{table(["Source", "Size", "Finding"], CANDIDATES)}

## Headline numbers

| Metric | Value |
|---|---|
| Data rows in source | {m["source_rows"]:,} |
| Malformed rows (field count ≠ header), **excluded** | {m["malformed"]:,} (independent Python byte count) |
| **India products** (`countries_tags` ∋ `en:india`) | **{m["india"]:,}** |
| …tagged India only | {m["india_only"]:,} |
| …with Indian barcode prefix `890` | {m["prefix_890"]:,} |
| Duplicate `code` values in India subset | {m["dup_codes"]:,} |
| Extract time (local Mac, **excludes** the 1.5 GB download) | {m["extract_s"]:,.0f} s |
| Peak process memory (DuckDB limit {MEMORY_LIMIT}) | {m["peak_mib"]:,.0f} MiB |
| India Parquet size (zstd) | {m["size_mb"]:,.1f} MB |

> Runtime on a GitHub Actions runner (download + extract) is measured in M5.

## Coverage funnel (what can reach a leaderboard)

{table(["Stage", "Products"], fmt(m["funnel"]))}

## Field completeness (India subset)

{table(["Field", "Missing rows", "% missing"], [(a, f"{b:,}", f"{c:.1f}%") for a, b, c in m["nulls"]])}

## DESIGN §6 rule impact (rows affected)

{table(["Rule", "Rows"], fmt(m["rules"]))}

## Palm-oil analysis tags

{table(["Tag", "Rows"], fmt(m["palm"]))}

## Barcode lengths (digits only, all lengths)

{table(["Length", "Rows"], fmt(m["code_lengths"]))}

## Top 60 OFF category tags in India (taxonomy input)

{table(["Tag", "Products"], fmt(m["top_cats"]))}
"""


def main() -> None:
    if not SOURCE.exists():
        sys.exit(f"Missing {SOURCE}. Download it first (see module docstring).")
    OUT_PARQUET.parent.mkdir(parents=True, exist_ok=True)
    OUT_REPORT.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.sql(f"SET memory_limit = '{MEMORY_LIMIT}'")
    report = render(gather(con))
    OUT_REPORT.write_text(report)
    print(report)


if __name__ == "__main__":
    main()
