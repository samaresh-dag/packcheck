"""Blind shelf-labelling page for the LLM shelf-label holdout (M7c QUALITY_BAR), and its scorer.

The page shows a product (front photo, name, brand, ingredients) and a list of shelves. It
never shows the LLM's pick, the current shelf or which group the product came from, so the
human label is an independent check of the LLM. Answers autosave in the browser;
Export CSV gives shelf_golden.csv.

Sample (drawn once, committed, reused; codes only, so even the file gives nothing away):
    100 products the site shows as AI-shelved (category_source = 'llm')  -> precision (the gate)
     40 products the LLM looked at and left on 'Other'                   -> what it missed
deterministic by md5, shuffled together, and never a product from golden_categories (the dev
labels tuned the LLM pass; the M3 holdout guards a different gate).

    uv run python -m scripts.make_shelf_review --serve   # then open http://localhost:8766
    uv run python -m scripts.make_shelf_review score shelf_golden.csv
"""

from __future__ import annotations

import argparse
import csv
import functools
import http.server
import json
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "scripts" / "shelf_review"
SAMPLE = HERE / "sample.csv"
TEMPLATE = HERE / "page.html"
OUT_DIR = ROOT / "data" / "shelf_review"  # gitignored: the rendered page
WAREHOUSE = ROOT / "data" / "packcheck.duckdb"
SEED = "m7c-llm-holdout-v2"
QUOTA = {"shelved": 100, "other": 40}
SLOT = "/*__DATA__*/{}"
PAGE_FIELDS = ("code", "name", "brand", "ingredients", "image_url")
PRECISION_GATE = 0.85
# Shelves merged after labelling began: an old label means the shelf it was merged into.
RETIRED = {"Everyday Biscuits": "Biscuits", "Crackers & Savoury": "Biscuits"}

# Which group a code is in, from what the site shows now (never stored in the sample).
GROUP_SQL = """
select g.code,
    case when g.category_source = 'llm' then 'shelved'
         when g.category_source = 'none' and l.category = 'Other' then 'other' end as grp,
    g.category
from gold.gold_products as g
inner join ref.llm_category_labels as l on g.code = l.code
where g.code not in (select code from ref.golden_categories)
"""

DRAW_SQL = f"""
select code from ({GROUP_SQL}) where grp = ? order by md5(code || ?) limit ?
"""

ITEMS_SQL = """
select g.code, g.name, coalesce(g.brand, ''), coalesce(left(g.ingredients_text, 300), ''),
    coalesce(g.image_url, '')
from gold.gold_products as g
where g.code in (select unnest(?::varchar[]))
"""

SHELVES_SQL = """
select category, aisle from ref.categories
where not is_family and category <> 'Other'
order by aisle, display_order
"""


def sample(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Codes from both groups, shuffled by md5 so the groups interleave."""
    codes = []
    for group, n in QUOTA.items():
        codes += [c for (c,) in con.execute(DRAW_SQL, [group, SEED, n]).fetchall()]
    keys = dict(
        con.execute(
            "select c, md5(c || ?) from unnest(?::varchar[]) t(c)", [SEED, codes]
        ).fetchall()
    )
    return sorted(codes, key=keys.__getitem__)


def write_sample(codes: list[str]) -> None:
    HERE.mkdir(parents=True, exist_ok=True)
    SAMPLE.write_text("code\n" + "".join(f"{c}\n" for c in codes))


def read_sample() -> list[str]:
    with SAMPLE.open() as f:
        return [r["code"] for r in csv.DictReader(f)]


def render(con: duckdb.DuckDBPyConnection, codes: list[str]) -> str:
    template = TEMPLATE.read_text()
    if template.count(SLOT) != 1:
        raise SystemExit(f"{TEMPLATE} must contain the data slot {SLOT!r} exactly once")
    found = {r[0]: r for r in con.execute(ITEMS_SQL, [codes]).fetchall()}
    items = [dict(zip(PAGE_FIELDS, found[c], strict=True)) for c in codes if c in found]
    shelves = [{"category": c, "aisle": a} for c, a in con.sql(SHELVES_SQL).fetchall()]
    payload = json.dumps({"items": items, "shelves": shelves}, ensure_ascii=False)
    # "</script>" or "<!--" inside a product name must not end or comment out the script tag
    payload = payload.replace("</", "<\\/").replace("<!--", "<\\!--")
    return template.replace(SLOT, payload)


def score(con: duckdb.DuckDBPyConnection, golden: Path) -> bool:
    """Human labels vs. what the site shows. Returns True when the precision gate passes."""
    with golden.open() as f:
        human = {
            r["code"]: RETIRED.get(r["expected_category"], r["expected_category"])
            for r in csv.DictReader(f)
        }
    shown = {c: (g, cat) for c, g, cat in con.sql(GROUP_SQL).fetchall()}
    sample = set(read_sample())
    stray = sorted(set(human) - sample)
    if stray:
        raise SystemExit(f"labels for codes outside the sample: {stray[:5]}")

    def judged(group: str) -> list[tuple[str, str, str]]:
        return [
            (c, shown[c][1], human[c])
            for c in sorted(sample)
            if c in human and human[c] != "unsure" and shown.get(c, (None,))[0] == group
        ]

    shelved, other = judged("shelved"), judged("other")
    right = [r for r in shelved if r[1] == r[2]]
    precision = len(right) / len(shelved) if shelved else 0.0
    missed = [r for r in other if r[2] != "Other"]
    print(
        f"AI-shelved: {len(right)}/{len(shelved)} right = {precision:.0%} (gate {PRECISION_GATE:.0%})"
    )
    for code, site, want in sorted(set(shelved) - set(right)):
        print(f"  wrong  {code}: site {site!r}, human {want!r}")
    print(f"left on Other: {len(missed)}/{len(other)} had a shelf the LLM missed")
    for code, _, want in missed:
        print(f"  missed {code}: human {want!r}")
    not_judged = len(sample) - len(shelved) - len(other)
    print(f"not judged (unlabelled, 'Can't tell', or no longer in its group): {not_judged}")
    return precision >= PRECISION_GATE


def serve(port: int) -> None:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(OUT_DIR))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as httpd:
        print(f"open http://localhost:{port}  (Ctrl+C to stop)")
        httpd.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd")
    s = sub.add_parser("score", help="score an exported shelf_golden.csv")
    s.add_argument("golden", type=Path)
    parser.add_argument("--serve", action="store_true", help="serve the page after building it")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()

    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    if args.cmd == "score":
        raise SystemExit(0 if score(con, args.golden) else 1)
    if SAMPLE.exists():
        codes = read_sample()
    else:
        codes = sample(con)
        write_sample(codes)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "index.html").write_text(render(con, codes))
    con.close()  # the page is static: don't hold the warehouse lock while serving (blocks dbt)
    print(f"{len(codes)} products -> {OUT_DIR / 'index.html'}")
    if args.serve:
        serve(args.port)


if __name__ == "__main__":
    main()
