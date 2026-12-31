"""Build the M7d golden-set review page: label photo on the left, empty boxes on the right.

The golden set measures how well the label check reads nutrition tables (DESIGN §12.1). A human
transcribes each label photo by hand, BLIND: OFF's numbers are never shown, so they can't anchor
what the human types (the same rule as the category golden set).

Sample (written once to scripts/label_review/sample.csv, then reused so the set never drifts):
  - "random"  70 complete, ranked products with an OFF nutrition photo (measures normal accuracy)
  - "suspect" 30 whose values look odd for their shelf (robust z-score) or already carry an
              implausible-value warning (measures whether wrong labels are caught), taken
              round-robin across reasons so no single error type dominates
  Split: 50 + 20 holdout, 20 + 10 dev, shuffled together, so the page doesn't reveal the stratum.

Run:  uv run python -m scripts.make_label_review            (sample if needed, write the page)
      uv run python -m scripts.make_label_review --serve    (then open http://localhost:8765)
Needs the built warehouse (scripts/dbt.sh build) and network access to OFF for photo metadata.
"""

from __future__ import annotations

import argparse
import csv
import functools
import hashlib
import http.server
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

import duckdb

from pipeline.config import ROOT

HERE = ROOT / "scripts" / "label_review"
SAMPLE = HERE / "sample.csv"
TEMPLATE = HERE / "page.html"
OUT_DIR = ROOT / "data" / "label_review"  # gitignored: the page and the API cache
WAREHOUSE = ROOT / "data" / "packcheck.duckdb"
OFF_API = (
    "https://world.openfoodfacts.org/api/v2/product/{code}.json?fields=images,image_nutrition_url"
)
USER_AGENT = "PackCheck/0.1 (label review; open data project)"
SEED = "m7d-golden-v1"
QUOTA = {"random": (50, 20), "suspect": (20, 10)}  # (holdout, dev) per stratum
PAUSE_S = 2.0  # between OFF reads: 0.7 s drew HTTP 429 after 15 requests (8 Dec 2026)
SLOT = "/*__ITEMS__*/[]"  # the exact slot in page.html the data replaces


@dataclass(frozen=True)
class Item:
    code: str
    split: str  # holdout | dev
    stratum: str  # random | suspect (kept out of the page)
    name: str
    brand: str
    photo_url: str  # OFF's selected nutrition crop, full size
    photo_raw_url: str  # the uncropped upload, in case the crop cut the table
    photo_uploaded_at: str  # ISO date, UTC


# Robust z (median / MAD) per shelf per nutrient: how far a value sits from its own shelf.
# Real high-protein products also score high, which is fine: this only picks candidates.
SUSPECT_SQL = """
with r as (
    select * from gold.gold_products
    where is_family_rep and not is_incomplete and category <> 'Other'
),
long as (
    select code, category, n.k as nutrient, n.v as v
    from r, unnest([
        {'k': 'kcal', 'v': kcal_100g}, {'k': 'protein', 'v': protein_100g},
        {'k': 'carbs', 'v': carbs_100g}, {'k': 'fat', 'v': fat_100g},
        {'k': 'sugars', 'v': sugars_100g}, {'k': 'sodium', 'v': sodium_mg_100g}
    ]) as t (n)
    where n.v is not null
),
stats as (
    select category, nutrient, median(v) as med, median(abs(v - med_v)) as mad
    from (select *, median(v) over (partition by category, nutrient) as med_v from long)
    group by all
),
scored as (
    select l.code,
        max(abs(l.v - s.med) / nullif(1.4826 * s.mad, 0)) as z,
        arg_max(l.nutrient, abs(l.v - s.med) / nullif(1.4826 * s.mad, 0)) as z_nutrient
    from long as l inner join stats as s using (category, nutrient)
    group by l.code
),
reasons as (
    select r.code, s.z, s.z_nutrient,
        list_sort(list_filter(r.dq_warnings, lambda w: w like 'implausible%'))[1] as warning
    from r left join scored as s using (code)
)
-- reason: the pipeline's own warning when it has one, else the nutrient that is most out of line
select code, coalesce(warning, 'odd_' || z_nutrient, 'none') as reason,
    coalesce(z, 0) + case when warning is not null then 100 else 0 end as score
from reasons
order by score desc, code
"""

RANDOM_SQL = """
select code from gold.gold_products
where is_family_rep and not is_incomplete and category <> 'Other'
order by hash(code || ?), code
"""


def full_size(url: str) -> str:
    """OFF image URLs end in .<size>.jpg (100, 200, 400, full)."""
    stem, _, _ = url.rsplit(".", 2)
    return f"{stem}.full.jpg"


def newest_nutrition_photo(product: dict) -> tuple[str, str, str] | None:
    """(crop URL, raw URL, upload date) of the most recently uploaded nutrition photo, any language.

    A newer photo can show a new recipe, so the newest one is what the label says today
    (DESIGN §12.1 rule 3). OFF only exposes the main language's URL, so the others are built
    from its folder.
    """
    images = product.get("images") or {}
    main = product.get("image_nutrition_url")
    if not main:
        return None
    folder = main.rsplit("/", 1)[0]
    best = None
    for key, sel in images.items():
        if not key.startswith("nutrition_") or not isinstance(sel, dict):
            continue
        raw = images.get(str(sel.get("imgid"))) or {}
        uploaded = raw.get("uploaded_t")
        if uploaded is None:
            continue
        candidate = (int(uploaded), key, str(sel.get("rev")), str(sel.get("imgid")))
        best = max(best, candidate) if best else candidate
    if best is None:
        return None
    uploaded, key, rev, imgid = best
    when = datetime.fromtimestamp(uploaded, UTC).date().isoformat()
    return f"{folder}/{key}.{rev}.full.jpg", f"{folder}/{imgid}.jpg", when


def fetch_product(code: str) -> dict:
    """OFF product JSON, cached on disk so a re-run makes no requests."""
    cache = OUT_DIR / "cache" / f"{code}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    url = OFF_API.format(code=urllib.parse.quote(code))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.load(resp)
            break
        except urllib.error.HTTPError as err:
            if err.code == 404:  # product deleted on OFF since the snapshot
                body = {}
                break
            if err.code != 429 or attempt == 5:
                raise
            # rate limited: wait as long as OFF asks (or back off), then retry
            time.sleep(float(err.headers.get("Retry-After") or 0) or 15 * 2**attempt)
    time.sleep(PAUSE_S)
    product = body.get("product") or {}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(product))
    return product


def draw(
    con: duckdb.DuckDBPyConnection, stratum: str, codes: list[str], taken: set[str]
) -> list[Item]:
    """Walk candidates in order, keeping those with a nutrition photo, until the quota is met."""
    holdout, dev = QUOTA[stratum]
    picked: list[Item] = []
    for code in codes:
        if len(picked) == holdout + dev:
            break
        if code in taken:
            continue
        photo = newest_nutrition_photo(fetch_product(code))
        if photo is None:
            continue
        name, brand = con.execute(
            "select name, coalesce(brand, '') from gold.gold_products where code = ?", [code]
        ).fetchall()[0]
        split = "holdout" if len(picked) < holdout else "dev"
        picked.append(Item(code, split, stratum, name, brand, *photo))
        taken.add(code)
    if len(picked) < holdout + dev:
        raise SystemExit(
            f"only {len(picked)} {stratum} products with a photo; need {holdout + dev}"
        )
    return picked


def interleave(rows: list[tuple[str, str, float]]) -> list[str]:
    """Round-robin over reasons, each in score order, so one error type (sodium unit slips are
    the most common) can't fill the whole suspect stratum."""
    by_reason: dict[str, list[str]] = {}
    for code, reason, _ in rows:
        if reason != "none":
            by_reason.setdefault(reason, []).append(code)
    queues = [by_reason[r] for r in sorted(by_reason)]
    out: list[str] = []
    for k in range(max((len(q) for q in queues), default=0)):
        out.extend(q[k] for q in queues if k < len(q))
    return out


def sample() -> list[Item]:
    with duckdb.connect(str(WAREHOUSE), read_only=True) as con:
        suspects = interleave(con.execute(SUSPECT_SQL).fetchall())
        randoms = [c for (c,) in con.execute(RANDOM_SQL, [SEED]).fetchall()]
        taken: set[str] = set()
        items = draw(con, "suspect", suspects, taken) + draw(con, "random", randoms, taken)
    # shuffle the strata together so position gives nothing away
    return sorted(items, key=lambda i: hashlib.sha256((SEED + i.code).encode()).hexdigest())


def write_sample(items: list[Item]) -> None:
    fields = list(Item.__dataclass_fields__)
    with SAMPLE.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(asdict(i) for i in items)


def read_sample() -> list[Item]:
    with SAMPLE.open(newline="") as fh:
        return [Item(**row) for row in csv.DictReader(fh)]


# Only these reach the page: identity and the photo, never OFF's values, the split or the stratum.
PAGE_FIELDS = ("code", "name", "brand", "photo_url", "photo_raw_url", "photo_uploaded_at")


def render(items: list[Item]) -> str:
    template = TEMPLATE.read_text()
    if template.count(SLOT) != 1:
        raise SystemExit(f"{TEMPLATE} must contain the data slot {SLOT!r} exactly once")
    data = [{k: getattr(i, k) for k in PAGE_FIELDS} for i in items]
    # </script> inside a product name must not close the script tag
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return template.replace(SLOT, payload)


def serve(port: int) -> None:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(OUT_DIR))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as httpd:
        print(f"open http://localhost:{port}  (Ctrl+C to stop)")
        httpd.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--serve", action="store_true", help="serve the page on localhost")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    if SAMPLE.exists():
        items = read_sample()
    else:
        items = sample()
        write_sample(items)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "index.html").write_text(render(items))
    n_hold = sum(i.split == "holdout" for i in items)
    print(f"{len(items)} products ({n_hold} holdout) -> {OUT_DIR / 'index.html'}")
    if args.serve:
        serve(args.port)


if __name__ == "__main__":
    main()
