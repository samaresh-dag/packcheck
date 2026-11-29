# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb==1.*"]
# ///
"""M0 spike: profile the Open Food Facts India subset before we build anything.

Answers the questions in DESIGN.md §4 with evidence:
  - Does the Hugging Face Parquet export work, and how fast/heavy is the India extract?
  - How many India products are there, and how complete are the fields we rely on?
  - Which OFF categories dominate (to seed the taxonomy)?

Run:  uv run spike/profile_off.py
Writes: data/spike/india_sample.parquet (gitignored) and docs/spikes/m0-source-profile.md
"""

from __future__ import annotations

import resource
import sys
import time
from pathlib import Path

import duckdb

SOURCE = "hf://datasets/openfoodfacts/product-database/food.parquet"
ROOT = Path(__file__).resolve().parent.parent
OUT_PARQUET = ROOT / "data" / "spike" / "india_sample.parquet"
OUT_REPORT = ROOT / "docs" / "spikes" / "m0-source-profile.md"
MEMORY_LIMIT = "2GB"  # QUALITY_BAR G4: prove the extract fits a small, fixed budget

# OFF nutrient names inside the nested `nutriments` list -> our column names.
NUTRIENTS = {
    "energy-kcal": "kcal",
    "energy-kj": "kj",
    "energy": "energy_kj_generic",
    "proteins": "protein",
    "carbohydrates": "carbs",
    "fat": "fat",
    "sugars": "sugars",
    "sodium": "sodium_g",
    "salt": "salt",
    "saturated-fat": "sat_fat",
    "trans-fat": "trans_fat",
}


def nutrient_expr(off_name: str, alias: str) -> str:
    # nutriments is a LIST<STRUCT(name, 100g, ...)>: pick the struct whose name matches.
    return f"""list_filter(nutriments, n -> n.name = '{off_name}')[1]."100g" AS {alias}_100g"""


def extract_india(con: duckdb.DuckDBPyConnection) -> float:
    """Project only needed columns, keep India rows, write a local Parquet. Returns seconds."""
    nutrient_cols = ",\n        ".join(nutrient_expr(k, v) for k, v in NUTRIENTS.items())
    sql = f"""
    COPY (
      SELECT
        code, product_name, generic_name, brands, categories_tags, countries_tags,
        nova_group, additives_n, ingredients_analysis_tags, ingredients_from_palm_oil_n,
        serving_size, serving_quantity, nutrition_data_per, last_modified_t, obsolete,
        {nutrient_cols}
      FROM '{SOURCE}'
      WHERE list_contains(countries_tags, 'en:india')
    ) TO '{OUT_PARQUET}' (FORMAT parquet, COMPRESSION zstd)
    """
    start = time.perf_counter()
    con.sql(sql)
    return time.perf_counter() - start


def null_rates(con: duckdb.DuckDBPyConnection) -> list[tuple[str, int, float]]:
    """% NULL per field we depend on. Name fields are lists, so 'empty list' also counts as missing."""
    checks = {
        "product_name": "len(product_name) = 0 OR product_name IS NULL",
        "brands": "brands IS NULL OR brands = ''",
        "categories_tags": "len(categories_tags) = 0 OR categories_tags IS NULL",
        "nova_group": "nova_group IS NULL",
        "additives_n": "additives_n IS NULL",
        "serving_quantity": "serving_quantity IS NULL",
        **{f"{v}_100g": f"{v}_100g IS NULL" for v in NUTRIENTS.values()},
        "kcal after kJ salvage": "coalesce(kcal_100g, kj_100g / 4.184, energy_kj_generic_100g / 4.184) IS NULL",
        "sodium after salt fallback": "coalesce(sodium_g_100g, salt_100g / 2.5) IS NULL",
        "INCOMPLETE (protein or kcal missing)": (
            "protein_100g IS NULL OR "
            "coalesce(kcal_100g, kj_100g / 4.184, energy_kj_generic_100g / 4.184) IS NULL"
        ),
    }
    total = con.sql("SELECT count(*) FROM india").fetchone()[0]
    rows = []
    for label, cond in checks.items():
        n = con.sql(f"SELECT count(*) FROM india WHERE {cond}").fetchone()[0]
        rows.append((label, n, 100 * n / total if total else 0.0))
    return rows


def markdown_table(headers: list[str], rows: list[tuple]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def main() -> None:
    OUT_PARQUET.parent.mkdir(parents=True, exist_ok=True)
    OUT_REPORT.parent.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect()
    con.sql(f"SET memory_limit = '{MEMORY_LIMIT}'")
    con.sql("INSTALL httpfs; LOAD httpfs;")

    total_rows = con.sql(f"SELECT num_rows FROM parquet_file_metadata('{SOURCE}')").fetchone()[0]
    extract_s = extract_india(con)
    # ru_maxrss is bytes on macOS, kilobytes on Linux.
    peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1 if sys.platform == "darwin" else 1 / 1024) / 1e6

    con.sql(f"CREATE VIEW india AS SELECT * FROM '{OUT_PARQUET}'")
    india = con.sql("SELECT count(*) FROM india").fetchone()[0]
    dup_codes = con.sql("SELECT count(*) - count(DISTINCT code) FROM india").fetchone()[0]
    code_lengths = con.sql(
        "SELECT length(regexp_replace(code, '[^0-9]', '', 'g')) AS len, count(*) AS n "
        "FROM india GROUP BY 1 ORDER BY n DESC LIMIT 8"
    ).fetchall()
    per_basis = con.sql(
        "SELECT coalesce(nutrition_data_per, 'NULL'), count(*) FROM india GROUP BY 1 ORDER BY 2 DESC"
    ).fetchall()
    top_cats = con.sql(
        "SELECT tag, count(*) n FROM (SELECT unnest(categories_tags) tag FROM india) "
        "GROUP BY 1 ORDER BY n DESC LIMIT 60"
    ).fetchall()
    obsolete = con.sql("SELECT count(*) FROM india WHERE obsolete").fetchone()[0]
    size_mb = OUT_PARQUET.stat().st_size / 1e6

    report = f"""# M0 Spike — Open Food Facts India profile

_Generated by `spike/profile_off.py` on {time.strftime('%Y-%m-%d')}. Source: `{SOURCE}`._

## Headline numbers

| Metric | Value |
|---|---|
| Global products in source | {total_rows:,} |
| **India products** | **{india:,}** |
| Duplicate `code` values in India subset | {dup_codes:,} |
| Obsolete products | {obsolete:,} |
| Extract time (remote scan → local Parquet) | {extract_s:,.0f} s |
| Peak process memory (DuckDB limit {MEMORY_LIMIT}) | {peak_mb:,.0f} MB |
| India Parquet size (zstd) | {size_mb:,.1f} MB |

## Field completeness (India subset)

{markdown_table(["Field", "Missing rows", "% missing"], [(a, f"{b:,}", f"{c:.1f}%") for a, b, c in null_rates(con)])}

## Barcode lengths (digits only)

{markdown_table(["Length", "Rows"], code_lengths)}

## Nutrition basis (`nutrition_data_per`)

{markdown_table(["Basis", "Rows"], per_basis)}

## Top 60 OFF category tags in India (taxonomy input)

{markdown_table(["Tag", "Products"], top_cats)}
"""
    OUT_REPORT.write_text(report)
    print(report)


if __name__ == "__main__":
    main()
