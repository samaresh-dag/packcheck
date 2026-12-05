"""The committed fixture must stay a faithful, edge-case-rich sample of the real export."""

from __future__ import annotations

import csv

import pytest

from tests.conftest import FIXTURE_TSV, ROOT

# Columns the pipeline reads (M0 spike); if OFF renames one, this fails before the ETL does.
REQUIRED_COLUMNS = {
    "code", "product_name", "generic_name", "brands", "categories_tags", "countries_tags",
    "ingredients_text", "ingredients_analysis_tags", "additives_n", "nova_group",
    "serving_size", "serving_quantity", "image_url", "last_modified_t",
    "energy-kcal_100g", "energy-kj_100g", "energy_100g", "proteins_100g",
    "carbohydrates_100g", "fat_100g", "fiber_100g", "sugars_100g", "sodium_100g",
    "salt_100g", "saturated-fat_100g", "trans-fat_100g",
}  # fmt: skip


@pytest.fixture(scope="module")
def lines() -> list[bytes]:
    return FIXTURE_TSV.read_bytes().splitlines()


@pytest.fixture(scope="module")
def rows(lines: list[bytes]) -> list[dict[str, str]]:
    header = lines[0].decode().split("\t")
    return [
        dict(zip(header, ln.decode("utf-8", "replace").split("\t"), strict=True))
        for ln in lines[1:]
    ]


def test_header_has_required_columns(lines: list[bytes]) -> None:
    header = set(lines[0].decode().split("\t"))
    assert header >= REQUIRED_COLUMNS, REQUIRED_COLUMNS - header


def test_every_row_has_header_field_count(lines: list[bytes]) -> None:
    expected = lines[0].count(b"\t")
    assert all(ln.count(b"\t") == expected for ln in lines[1:])


def test_codes_unique_and_size_reasonable(rows: list[dict[str, str]]) -> None:
    codes = [r["code"] for r in rows]
    assert len(codes) == len(set(codes))
    # ~200 edge-case rows + the ~780 golden-set products (dev sets + the v5 holdout); a cap
    # keeps the repo small
    assert 150 <= len(rows) <= 1200


def test_contains_in_scope_and_out_of_scope_rows(rows: list[dict[str, str]]) -> None:
    india = [r for r in rows if "en:india" in r["countries_tags"].split(",")]
    assert len(india) >= 150, "most rows should be India"
    assert len(india) < len(rows), "need non-India rows to test the country filter"


def test_every_category_is_represented(rows: list[dict[str, str]]) -> None:
    """Ties the fixture to the taxonomy seed: each category has >= 1 tagged fixture row."""
    with (ROOT / "transform/seeds/category_tag_map.csv").open() as fh:
        tag_to_cat = {r["off_tag"]: r["category"] for r in csv.DictReader(fh)}
    with (ROOT / "transform/seeds/categories.csv").open() as fh:
        all_cats = {r["category"] for r in csv.DictReader(fh)}
    seen = {tag_to_cat[t] for r in rows for t in r["categories_tags"].split(",") if t in tag_to_cat}
    assert all_cats - seen == set()


def _num(r: dict[str, str], col: str) -> float | None:
    try:
        return float(r[col])
    except ValueError:
        return None


# Each edge case DESIGN.md §6 relies on must stay present when the fixture is regenerated.
EDGE_CASES = {
    "kJ only (kcal salvage)": lambda r: (
        _num(r, "energy-kcal_100g") is None and _num(r, "energy-kj_100g") is not None
    ),
    "missing protein (incomplete)": lambda r: _num(r, "proteins_100g") is None,
    "macro > 100 g (reject)": lambda r: any(
        (_num(r, c) or 0) > 100 for c in ("proteins_100g", "carbohydrates_100g", "fat_100g")
    ),
    "protein vs kcal impossible (reject)": lambda r: (
        (_num(r, "proteins_100g") or 0) * 4 > 1.15 * (_num(r, "energy-kcal_100g") or 0) + 10
    ),
    "palm oil: may contain": lambda r: "en:may-contain-palm-oil" in r["ingredients_analysis_tags"],
    "palm oil: unknown": lambda r: "en:palm-oil-content-unknown" in r["ingredients_analysis_tags"],
    "barcode > 14 digits": lambda r: len("".join(ch for ch in r["code"] if ch.isdigit())) > 14,
    "8-digit barcode": lambda r: len(r["code"]) == 8,
    "kcal < 10 (near-zero energy)": lambda r: 0 < (_num(r, "energy-kcal_100g") or 99) < 10,
}


@pytest.mark.parametrize("name", list(EDGE_CASES))
def test_edge_case_present(rows: list[dict[str, str]], name: str) -> None:
    assert any(EDGE_CASES[name](r) for r in rows), f"fixture lost edge case: {name}"


def test_fixture_contains_every_golden_product() -> None:
    """CI measures classification precision on the fixture, so every labelled product must be in it."""
    golden = {
        r["code"]
        for r in csv.DictReader((ROOT / "transform" / "seeds" / "golden_categories.csv").open())
    }
    lines = FIXTURE_TSV.read_text("utf-8").split("\n")[1:]
    codes = {ln.split("\t", 1)[0] for ln in lines if ln}
    assert len(golden) >= 100 and golden <= codes
