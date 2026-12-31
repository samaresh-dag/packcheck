"""LLM shelf labels for products no rule can place (M7c, DESIGN §12 item 6).

    queue:  every complete product still on 'Other' with no tag/rule match (category_source =
            'none') and no valid label yet -> pipe-separated batches an LLM reads (name, brand,
            specific OFF tags, ingredients, kcal/protein/fat/sugar).
    merge:  label files ("code,category" lines) -> transform/seeds/llm_category_labels.csv.

A label is tied to the exact evidence it was made from: input_md5 = md5 of Silver's name_text,
brand and ingredients_text (INPUT_MD5_SQL; gold_product_categories.sql uses the same expression,
tested). If OFF changes any of them, the label stops applying (dbt joins on the hash) and the
product returns to the queue: a label is never trusted for a product it didn't see. This matters
most for the ~300 "Unnamed product" rows, where brand and ingredients were the whole evidence. 'Other' rows are
kept on purpose: "looked at, no shelf fits" is a decision, so the queue doesn't re-ask.

    uv run python -m scripts.llm_shelf_labels queue --out <dir>
    uv run python -m scripts.llm_shelf_labels merge <label files...>
    uv run python -m scripts.llm_shelf_labels podium --out <file>

    podium: every AI-shelved product in the top 20 of its shelf under any of the six sorts, for
            review one by one (the M7c gate: leaderboards are judged by their top spots).
"""

from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
WAREHOUSE = ROOT / "data" / "packcheck.duckdb"
SEED = ROOT / "transform" / "seeds" / "llm_category_labels.csv"
SEED_COLUMNS = ("code", "category", "input_md5", "labelled_by", "label_version")
LABELLED_BY = "claude-opus-5-5"
LABEL_VERSION = "v1"
BATCH = 250

# OFF parent tags that say nothing about the shelf; dropped so the specific ones fit.
GENERIC_TAGS = frozenset(
    {
        "plant-based-foods",
        "plant-based-foods-and-beverages",
        "beverages-and-beverages-preparations",
        "cereals-and-potatoes",
        "cereals-and-their-products",
        "snacks",
        "beverages",
        "groceries",
        "dairies",
        "fermented-foods",
        "fermented-milk-products",
        "sweet-snacks",
        "salty-snacks",
        "seeds",
        "farming-products",
        "condiments",
        "fruits-and-vegetables-based-foods",
    }
)

# What the labeller saw, hashed. Keep in step with gold_product_categories.sql (tested).
INPUT_MD5_SQL = (
    "md5(s.name_text || '|' || coalesce(s.brand, '') || '|' || coalesce(s.ingredients_text, ''))"
)

QUEUE_SQL = """
select g.code, s.name_text, g.name, g.brand, s.category_tags, coalesce(g.ingredients_text, ''),
    g.kcal_100g, g.protein_100g, g.fat_100g, g.sugars_100g
from gold.gold_products as g
inner join silver.silver_products as s using (code)
left join {labels} as l
    on g.code = l.code and l.input_md5 = {input_md5}
where g.category = 'Other' and g.category_source = 'none' and not g.is_incomplete
    and l.code is null
order by g.code
"""


PODIUM_SIZE = 20
# The six leaderboard sorts (sql/schema.sql shelf_ranking), as ascending keys; unknown sorts last.
# Close to the site's ranking, not identical (the site also drops doubtful values): it can only
# list a few extra products, which costs a little review time, never a missed one.
SORT_KEYS = (
    "-protein_100g",
    "-fiber_100g",
    "sugars_100g",
    "sodium_mg_100g",
    "fat_100g",
    "kcal_100g",
)
RANKED = """
from gold.gold_products
where not is_incomplete and is_family_rep and category <> 'Other'
    and not list_contains(dq_warnings, 'implausible_energy_density')
"""
PODIUM_SQL = """
select g.category, g.code, g.name, coalesce(g.brand, ''), coalesce(g.ingredients_text, ''),
    g.kcal_100g, g.protein_100g, g.fat_100g, g.sugars_100g, g.category_source
from gold.gold_products as g
where ({every_source} or g.category_source = 'llm') and g.code in ({podium})
order by g.category, g.name
"""


def podium_sql(every_source: bool = False) -> str:
    tops = " union ".join(
        f"select code from (select code, row_number() over (partition by category "
        f"order by {key} asc nulls last, code) as rn {RANKED}) where rn <= {PODIUM_SIZE}"
        for key in SORT_KEYS
    )
    return PODIUM_SQL.format(podium=tops, every_source=str(every_source).lower())


def podium(out: Path, every_source: bool = False) -> None:
    """With every_source, all podium products (tag, rule, manual and LLM shelves): a rule
    misfires too (Rogers "Ice Cream Drink" on Ice Cream, user report 10 Dec 2026)."""
    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    rows = con.sql(podium_sql(every_source)).fetchall()
    lines, shelf = [], None
    for category, code, name, brand, ingredients, *values, source in rows:
        if category != shelf:
            lines.append(f"\n## {category}")
            shelf = category
        line = queue_line((code, name.lower(), name, brand, [], ingredients, *values))
        # a nameless product with nothing to judge it by still holds a podium spot: list it
        lines.append(f"{line or code + '|(no name, tag or ingredients)'}|{source}")
    out.write_text("\n".join(line for line in lines if line) + "\n")
    what = "products" if every_source else "AI-shelved products"
    print(f"{len(rows)} {what} on a top-{PODIUM_SIZE} podium -> {out}")


def queue_line(row: tuple) -> str | None:
    """One product as the labeller sees it, or None when there is nothing to judge."""
    code, name_text, name, brand, tags, ingredients, kcal, protein, fat, sugars = row
    tags = [t.split(":", 1)[-1] for t in tags or []]
    tags = [t for t in tags if t not in GENERIC_TAGS][:4]
    if name_text.strip() in ("", "unnamed product") and not tags and not ingredients:
        return None  # no name, tag or ingredient: an LLM would only guess
    ingredients = re.sub(r"\s+", " ", ingredients)[:70]

    def num(x: float | None) -> str:
        return "" if x is None else f"{x:.0f}"

    values = "/".join(num(v) for v in (kcal, protein, fat, sugars))
    return f"{code}|{name}|{brand or ''}|{','.join(tags)}|{ingredients}|{values}"


def queue(out: Path) -> None:
    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    seeded = con.sql(
        "select count(*) from information_schema.tables "
        "where table_schema = 'ref' and table_name = 'llm_category_labels'"
    ).fetchall()[0][0]
    labels = (
        "ref.llm_category_labels"
        if seeded
        else "(select ''::varchar as code, ''::varchar as input_md5 where false)"
    )
    sql = QUEUE_SQL.format(labels=labels, input_md5=INPUT_MD5_SQL)
    lines = [line for row in con.sql(sql).fetchall() if (line := queue_line(row))]
    out.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(lines), BATCH):
        (out / f"batch_{i // BATCH:02d}.txt").write_text("\n".join(lines[i : i + BATCH]) + "\n")
    print(f"{len(lines)} products to label in {out}")


def read_labels(files: list[Path], categories: set[str]) -> dict[str, str]:
    """Later files win, so a correction file can follow the first pass."""
    labels: dict[str, str] = {}
    for f in files:
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            code, category = (part.strip() for part in line.split(",", 1))
            if category not in categories:
                raise SystemExit(f"{f}: unknown shelf {category!r} for {code}")
            labels[code] = category
    return labels


def merge(files: list[Path]) -> None:
    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    leaf = {
        c for (c,) in con.sql("select category from ref.categories where not is_family").fetchall()
    }
    labels = read_labels(files, leaf)
    hashes = dict(
        con.sql(
            f"select s.code, {INPUT_MD5_SQL} from silver.silver_products as s where s.code in "
            "(select unnest(?::varchar[]))",
            params=[list(labels)],
        ).fetchall()
    )
    missing = sorted(set(labels) - set(hashes))
    if missing:
        raise SystemExit(f"labels for codes not in Silver: {missing[:5]}")

    rows = {}
    if SEED.exists():  # keep earlier labels; a new label for the same code replaces its row
        with SEED.open() as f:
            rows = {r["code"]: r for r in csv.DictReader(f)}
    for code, category in labels.items():
        rows[code] = {
            "code": code,
            "category": category,
            "input_md5": hashes[code],
            "labelled_by": LABELLED_BY,
            "label_version": LABEL_VERSION,
        }
    with SEED.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SEED_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows[c] for c in sorted(rows))
    shelved = sum(r["category"] != "Other" for r in rows.values())
    print(f"{len(rows)} labels in {SEED.name} ({shelved} shelved, {len(rows) - shelved} Other)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("queue", help="export unlabelled products in batches")
    q.add_argument("--out", type=Path, required=True)
    m = sub.add_parser("merge", help="merge 'code,category' label files into the seed")
    m.add_argument("files", nargs="+", type=Path)
    p = sub.add_parser("podium", help="AI-shelved products in any shelf's top 20, for review")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--all", action="store_true", help="every shelf source, not only the LLM's")
    args = parser.parse_args()
    if args.cmd == "queue":
        queue(args.out)
    elif args.cmd == "merge":
        merge(args.files)
    else:
        podium(args.out, every_source=args.all)


if __name__ == "__main__":
    main()
