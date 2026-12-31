"""Build tests/fixtures/off_sample.tsv: ~200 real OFF rows chosen to hit every DESIGN.md edge case.

Why real rows, copied byte-for-byte: tests then exercise the exact export format (no quoting,
comma-joined tags, odd bytes), not a hand-written imitation that's cleaner than reality.
Deterministic: each group is ordered by hash(code), so re-running picks the same rows from
the same dump. Data is © Open Food Facts contributors, ODbL (see tests/fixtures/README.md).

Run: uv run python -m scripts.make_fixture   (needs data/raw/off_products.csv.gz)
"""

from __future__ import annotations

import csv
import gzip
import sys

import duckdb

from pipeline.config import ROOT, load_settings

OUT = ROOT / "tests" / "fixtures" / "off_sample.tsv"
GOLDEN = ROOT / "transform" / "seeds" / "golden_categories.csv"
SETTINGS = load_settings()

KCAL = "coalesce(kcal, kj / 4.184, energy / 4.184)"
COMPLETE = f"protein IS NOT NULL AND {KCAL} IS NOT NULL"

# One "taxonomy" group per DESIGN §7 category, keyed by a representative real OFF tag.
TAXONOMY_TAGS = [
    "en:milks",
    "en:flavoured-milks",
    "en:yogurts",
    "en:curd",
    "en:paneer",
    "en:cheeses",
    "en:ghee",
    "en:butters",
    "en:ice-creams",
    "en:protein-bars",
    "en:protein-powders",
    "en:protein-shakes",
    "en:biscuits",
    "en:chocolate-biscuits",
    "en:potato-crisps",
    "en:namkeen",
    "en:chocolates",
    "en:breakfast-cereals",
    "en:mueslis",
    "en:rolled-oats",
    "en:peanut-butters",
    "en:breads",
    "en:instant-noodles",
    "en:pastas",
    "en:meals",
    "en:fruit-juices",
    "en:sodas",
    "en:ketchup",
    "en:sauces",
    "en:milk-powders",
    "en:dehydrated-beverages",
    "en:baby-milks",
]

# (group name, SQL predicate over the india table, rows to take)
# Not here because M0 found 0 India rows: "energy_100g only" and "salt only". Those fallback
# paths get synthetic unit tests in M3 instead.
GROUPS: list[tuple[str, str, int]] = [
    *[(f"taxonomy {t}", f"{COMPLETE} AND list_contains(tags, '{t}')", 4) for t in TAXONOMY_TAGS],
    ("incomplete: no protein/kcal", f"NOT ({COMPLETE})", 12),
    ("uncategorised but complete", f"{COMPLETE} AND coalesce(len(tags), 0) = 0", 12),
    ("kJ only (salvage)", "kcal IS NULL AND kj IS NOT NULL AND protein IS NOT NULL", 5),
    ("reject: macro > 100", "greatest(protein, carbs, fat, sugars, sat_fat) > 100", 3),
    ("reject: kcal > 950", f"{KCAL} > 950", 3),
    ("reject: protein vs kcal", f"4 * protein > 1.15 * {KCAL} + 10", 4),
    ("edge: trace protein, ~0 kcal", f"protein BETWEEN 0.01 AND 2 AND {KCAL} < 3", 3),
    ("edge: kcal < 10 (near-zero energy)", f"{COMPLETE} AND {KCAL} > 0 AND {KCAL} < 10", 3),
    ("warn: sugars > carbs", "sugars > carbs + 1", 3),
    ("warn: sat_fat > fat", "sat_fat > fat + 0.5", 3),
    ("warn: fibre > carbs", "fiber > carbs + 1", 3),
    ("palm: may-contain", "ingredients_analysis_tags LIKE '%en:may-contain-palm-oil%'", 3),
    ("palm: content unknown", "ingredients_analysis_tags LIKE '%en:palm-oil-content-unknown%'", 3),
    ("palm: contains", "regexp_matches(ingredients_analysis_tags, 'en:palm-oil(,|$)')", 3),
    ("sodium and salt disagree", "abs(salt / 2.5 - sodium) > 0.01", 3),
    ("nova 4", f"{COMPLETE} AND nova = 4", 3),
    ("barcode 8 digits", "length(code) = 8", 3),
    ("barcode > 14 digits", "length(regexp_replace(code, '[^0-9]', '', 'g')) > 14", 3),
    ("India + another country", "len(countries) > 1", 3),
    # M7c shelves no tag group reaches (appended last, so every earlier pick stays the same)
    ("shelf: popcorn", f"{COMPLETE} AND regexp_matches(name, 'pop ?corn')", 3),
    ("shelf: mass gainer", f"{COMPLETE} AND regexp_matches(name, 'gainer')", 2),
]

# Rows that must be EXCLUDED by the country filter (negative test cases).
NON_INDIA = [
    ("not India: France", "en:france", 3),
    ("not India: United States", "en:united-states", 3),
]


def load(con: duckdb.DuckDBPyConnection) -> None:
    num = lambda c: f'TRY_CAST("{c}" AS DOUBLE)'  # noqa: E731
    con.sql(f"""
      CREATE TABLE src AS
      SELECT code,
             string_split(countries_tags, ',') AS countries,
             list_filter(string_split(categories_tags, ','), lambda x: x <> '') AS tags,
             ingredients_analysis_tags,
             lower(coalesce(product_name, '')) AS name,
             {num("energy-kcal_100g")} kcal, {num("energy-kj_100g")} kj, {num("energy_100g")} energy,
             {num("proteins_100g")} protein, {num("carbohydrates_100g")} carbs, {num("fat_100g")} fat,
             {num("sugars_100g")} sugars, {num("saturated-fat_100g")} sat_fat,
             {num("fiber_100g")} fiber, {num("sodium_100g")} sodium, {num("salt_100g")} salt,
             {num("nova_group")} nova
      FROM read_csv('{SETTINGS.raw_csv}', delim = '\\t', quote = '', escape = '',
                    header = true, all_varchar = true)
    """)
    con.sql("CREATE TABLE india AS SELECT * FROM src WHERE list_contains(countries, 'en:india')")


def pick_codes(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """Return {code: group}. A code keeps the first group that picked it."""
    chosen: dict[str, str] = {}
    for group, pred, n in GROUPS:
        rows = con.sql(
            f"""
          SELECT code FROM india WHERE ({pred}) AND code NOT IN (SELECT unnest(?::VARCHAR[]))
          ORDER BY hash(code) LIMIT {n}""",
            params=[list(chosen)],
        ).fetchall()
        if not rows:
            sys.exit(
                f"No rows for fixture group {group!r}: the upstream data changed; update GROUPS."
            )
        chosen.update({c: group for (c,) in rows})
    for group, country, n in NON_INDIA:
        rows = con.sql(f"""
          SELECT code FROM src WHERE list_contains(countries, '{country}')
            AND NOT list_contains(countries, 'en:india')
          ORDER BY hash(code) LIMIT {n}""").fetchall()
        chosen.update({c: group for (c,) in rows})
    # Last, so the edge-case groups above pick exactly what they picked before: every
    # golden-set product, so CI measures classification precision on each PR (QUALITY_BAR M3).
    golden = [r["code"] for r in csv.DictReader(GOLDEN.open())]
    found = {
        c
        for (c,) in con.sql(
            "SELECT code FROM india WHERE list_contains(?, code)", params=[golden]
        ).fetchall()
    }
    if missing := sorted(set(golden) - found):
        sys.exit(f"Golden products missing from the dump: {missing[:5]}... Relabel or drop them.")
    for c in golden:
        chosen.setdefault(c, "golden set")
    return chosen


def copy_lines(codes: set[str]) -> int:
    """Copy the header + selected lines verbatim from the gzip, in file order."""
    written = 0
    with gzip.open(SETTINGS.raw_csv, "rb") as src, OUT.open("wb") as dst:
        dst.write(next(src))
        for line in src:
            if line.split(b"\t", 1)[0].decode("utf-8", "replace") in codes:
                dst.write(line)
                written += 1
    return written


def main() -> None:
    if not SETTINGS.raw_csv.exists():
        sys.exit(f"Missing {SETTINGS.raw_csv}. See CLAUDE.md Commands to download it.")
    con = duckdb.connect()
    con.sql(f"SET memory_limit = '{SETTINGS.duckdb_memory_limit}'")
    load(con)
    chosen = pick_codes(con)
    written = copy_lines(set(chosen))
    groups = sorted({g for g in chosen.values()})
    print(f"Wrote {written} rows ({len(groups)} groups) to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
