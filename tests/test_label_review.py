"""M7d golden-set review page (scripts/make_label_review.py): blind, newest photo, stable sample."""

from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from scripts import make_label_review as lr

FOLDER = "https://images.openfoodfacts.org/images/products/890/422/169/7860"


def item(code: str = "8904221697860", **kw: str) -> lr.Item:
    base = dict(
        code=code,
        split="holdout",
        stratum="suspect",
        name="Whey",
        brand="Atom",
        photo_url=f"{FOLDER}/nutrition_en.14.full.jpg",
        photo_raw_url=f"{FOLDER}/3.jpg",
        photo_uploaded_at="2025-11-13",
    )
    return lr.Item(**{**base, **kw})


def page_items(html: str) -> list[dict]:
    m = re.search(r"const ITEMS = (\[.*?\]);\n", html, re.S)
    assert m, "data slot not filled"
    return json.loads(m.group(1).replace("<\\/", "</"))


def test_newest_nutrition_photo_wins_across_languages() -> None:
    """A newer photo may show a new recipe (DESIGN §12.1 rule 3): pick it, whatever its language."""
    product = {
        "image_nutrition_url": f"{FOLDER}/nutrition_en.14.400.jpg",
        "images": {
            "nutrition_en": {"imgid": "3", "rev": 14},
            "nutrition_fr": {"imgid": "2", "rev": "5"},
            "front_en": {"imgid": "9", "rev": 20},  # not a nutrition photo, even if newest
            "2": {"uploaded_t": 1_800_000_000},
            "3": {"uploaded_t": 1_763_029_353},
            "9": {"uploaded_t": 1_900_000_000},
        },
    }
    crop, raw, when = lr.newest_nutrition_photo(product)
    assert crop == f"{FOLDER}/nutrition_fr.5.full.jpg"
    assert raw == f"{FOLDER}/2.jpg"
    assert when == "2027-01-15"


@pytest.mark.parametrize(
    "product",
    [
        {},
        {"images": {"front_en": {"imgid": "1"}}},
        {"image_nutrition_url": f"{FOLDER}/n.1.400.jpg", "images": {}},
    ],
)
def test_no_nutrition_photo_is_none(product: dict) -> None:
    assert lr.newest_nutrition_photo(product) is None


def test_page_is_blind() -> None:
    """Only identity and the photo reach the page: no OFF value, split or stratum."""
    html = lr.render([item(), item("1234567890128", split="dev", stratum="random")])
    rows = page_items(html)
    assert [set(r) for r in rows] == [set(lr.PAGE_FIELDS)] * 2
    for word in ("holdout", "suspect", "stratum", "protein_100g", "kcal_100g"):
        assert word not in json.dumps(rows)


def test_a_product_name_cannot_close_the_script_tag() -> None:
    html = lr.render([item(name="Evil</script><script>alert(1)</script>")])
    assert "</script><script>alert" not in html
    assert page_items(html)[0]["name"] == "Evil</script><script>alert(1)</script>"


def test_template_has_exactly_one_data_slot() -> None:
    assert lr.TEMPLATE.read_text().count(lr.SLOT) == 1


def test_sample_round_trips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The committed sample is the golden set's identity: reading it back changes nothing."""
    monkeypatch.setattr(lr, "SAMPLE", tmp_path / "sample.csv")
    items = [item(), item("1234567890128", name='Comma, "quoted" name', split="dev")]
    lr.write_sample(items)
    assert lr.read_sample() == items


def test_suspect_score_puts_impossible_label_first() -> None:
    """93 g protein among 86-91 g isolates scores highest; an implausible-value warning
    outranks any z-score; incomplete, non-representative and 'Other' rows never enter."""
    con = duckdb.connect()
    con.execute("create schema gold")
    con.execute("""
        create table gold.gold_products (
            code varchar, category varchar, is_family_rep boolean, is_incomplete boolean,
            kcal_100g double, protein_100g double, carbs_100g double, fat_100g double,
            sugars_100g double, sodium_mg_100g double, dq_warnings varchar[])
    """)
    rows = [
        (f"iso{i}", "Protein Powders", True, False, 360 + 4 * i, 86 + i % 6, 3, 1.5, 1, 150, [])
        for i in range(20)
    ]
    rows += [
        ("asitis", "Protein Powders", True, False, 427, 93.3, 3.7, 4.7, 1, 150, []),
        (
            "perserving",
            "Protein Powders",
            True,
            False,
            135,
            27,
            4.7,
            1,
            1,
            150,
            ["implausible_energy_density"],
        ),
        ("incomplete", "Protein Powders", True, True, None, 99, 0, 0, 0, 0, []),
        ("notrep", "Protein Powders", False, False, 400, 99, 0, 0, 0, 0, []),
        ("other", "Other", True, False, 400, 99, 0, 0, 0, 0, []),
    ]
    con.executemany("insert into gold.gold_products values (?,?,?,?,?,?,?,?,?,?,?)", rows)
    rows = con.execute(lr.SUSPECT_SQL).fetchall()
    ranked = [code for code, _, _ in rows]
    assert ranked[:2] == ["perserving", "asitis"]
    assert dict((c, r) for c, r, _ in rows)["perserving"] == "implausible_energy_density"
    assert dict((c, r) for c, r, _ in rows)["asitis"] == "odd_protein"
    assert not {"incomplete", "notrep", "other"} & set(ranked)


def test_suspects_rotate_across_reasons() -> None:
    """Sodium slips are the commonest error; they must not crowd out the other kinds."""
    rows = [
        ("s1", "implausible_high_sodium", 190.0),
        ("s2", "implausible_high_sodium", 180.0),
        ("s3", "implausible_high_sodium", 170.0),
        ("e1", "implausible_energy_density", 150.0),
        ("p1", "odd_protein", 40.0),
        ("p2", "odd_protein", 30.0),
        ("n1", "none", 0.0),
    ]
    assert lr.interleave(rows) == ["e1", "s1", "p1", "s2", "p2", "s3"]
