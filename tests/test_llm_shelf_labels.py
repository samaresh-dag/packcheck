"""M7c LLM shelf labels: the queue the LLM reads, the seed merge, and the blind holdout page."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import duckdb
import pytest

from scripts import llm_shelf_labels as lsl
from scripts import make_shelf_review as msr


def test_input_hash_is_the_one_dbt_uses() -> None:
    """dbt's llm_label join and the merge must hash the same evidence the same way."""
    model = (lsl.ROOT / "transform/models/gold/gold_product_categories.sql").read_text()
    assert f"l.input_md5 = {lsl.INPUT_MD5_SQL}" in model


def test_input_hash_covers_name_brand_and_ingredients() -> None:
    con = duckdb.connect()
    con.sql("create table s as select * from (values ('1', 'unnamed product', 'Amul', 'milk'), "
            "('2', 'unnamed product', 'Amul', 'milk, sugar'), ('3', 'unnamed product', null, null), "
            "('4', 'unnamed product', 'Nestle', 'milk')) t(code, name_text, brand, ingredients_text)")  # fmt: skip
    hashes = [h for (h,) in con.sql(f"select {lsl.INPUT_MD5_SQL} from s order by code").fetchall()]
    assert None not in hashes and len(set(hashes)) == 4  # NULL brand/ingredients still hash


def test_queue_line_keeps_specific_tags_only() -> None:
    row = (
        "123", "katak batak", "Katak Batak", "Balaji",
        ["en:snacks", "en:salty-snacks", "en:appetizers"], "Peanut (52%),  Wheat\nFlour",
        624.4, 19.0, 45.2, None,
    )  # fmt: skip
    assert (
        lsl.queue_line(row)
        == "123|Katak Batak|Balaji|appetizers|Peanut (52%), Wheat Flour|624/19/45/"
    )


def test_queue_skips_products_with_nothing_to_judge() -> None:
    row = ("123", "unnamed product", "Unnamed product", None, [], "", 100.0, 5.0, None, None)
    assert lsl.queue_line(row) is None


def test_labels_reject_unknown_shelf_and_later_file_wins(tmp_path: Path) -> None:
    first, fix = tmp_path / "a.txt", tmp_path / "b.txt"
    first.write_text("1,Namkeen\n2,Cookies\n")
    fix.write_text("2,Other\n")
    assert lsl.read_labels([first, fix], {"Namkeen", "Cookies", "Other"}) == {
        "1": "Namkeen",
        "2": "Other",
    }
    (tmp_path / "bad.txt").write_text("3,Biscuits & Cookies\n")  # a family, not a leaf shelf
    with pytest.raises(SystemExit, match="unknown shelf"):
        lsl.read_labels([tmp_path / "bad.txt"], {"Namkeen", "Cookies"})


def test_seed_is_sorted_unique_and_complete() -> None:
    with lsl.SEED.open() as f:
        rows = list(csv.DictReader(f))
    codes = [r["code"] for r in rows]
    assert codes == sorted(codes) and len(codes) == len(set(codes))
    assert all(len(r["input_md5"]) == 32 and r["labelled_by"] for r in rows)


@pytest.fixture
def review_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.sql("create schema ref; create schema gold")
    con.sql("create table ref.categories as select * from (values "
            "('Namkeen', 'Snacks', false, 1), ('Biscuits & Cookies', 'Snacks', true, 2), "
            "('Other', 'Other', false, 3)) t(category, aisle, is_family, display_order)")  # fmt: skip
    con.sql("create table gold.gold_products as select * from (values "
            "('1', 'Bhujia', 'Haldiram', 'Gram flour', 'http://img/1', 'Namkeen', 'llm'), "
            "('2', 'Tea </script><!--', null, null, null, 'Other', 'none'), "
            "('3', 'Sev', null, null, null, 'Namkeen', 'llm'), "
            "('4', 'Chakli', null, null, null, 'Namkeen', 'llm'), "
            "('5', 'Golden', null, null, null, 'Namkeen', 'llm')) "
            "t(code, name, brand, ingredients_text, image_url, category, category_source)")  # fmt: skip
    con.sql("create table ref.llm_category_labels as select * from (values "
            "('1', 'Namkeen'), ('2', 'Other'), ('3', 'Namkeen'), ('4', 'Namkeen'), ('5', 'Namkeen')) "
            "t(code, category)")  # fmt: skip
    con.sql("create table ref.golden_categories as select '5' as code")
    return con


def test_review_page_is_blind(review_db, monkeypatch, tmp_path: Path) -> None:
    template = tmp_path / "page.html"
    template.write_text(f"<script>const DATA = {msr.SLOT};</script>")
    monkeypatch.setattr(msr, "TEMPLATE", template)
    page = msr.render(review_db, ["1", "2"])
    script = page.split("const DATA = ")[1].split(";</script>")[0]
    payload = json.loads(script.replace("<\\/", "</").replace("<\\!--", "<!--"))
    assert [set(i) for i in payload["items"]] == [set(msr.PAGE_FIELDS)] * 2
    assert "Namkeen" not in json.dumps(payload["items"])  # the LLM's pick never reaches the page
    assert "</script>" not in script and "<!--" not in script
    # only final shelves: families are never a valid answer, 'Other' is a separate option
    assert [s["category"] for s in payload["shelves"]] == ["Namkeen"]


def test_draw_skips_the_golden_set(review_db, monkeypatch) -> None:
    monkeypatch.setattr(msr, "QUOTA", {"shelved": 10, "other": 10})
    assert sorted(msr.sample(review_db)) == ["1", "2", "3", "4"]  # '5' is in golden_categories


def test_score_precision_and_misses(review_db, monkeypatch, tmp_path: Path, capsys) -> None:
    sample = tmp_path / "sample.csv"
    sample.write_text("code\n1\n2\n3\n4\n")
    monkeypatch.setattr(msr, "SAMPLE", sample)
    golden = tmp_path / "shelf_golden.csv"
    golden.write_text(
        "code,expected_category,note,labelled_at\n"
        "1,Namkeen,,\n3,Cookies,,\n4,unsure,,\n2,Namkeen,,\n"
    )
    assert msr.score(review_db, golden) is False  # 1 of 2 judged = 50% < 85%
    out = capsys.readouterr().out
    assert "1/2 right = 50%" in out and "1/1 had a shelf the LLM missed" in out
    assert "not judged" in out and ": 1" in out  # the 'unsure' one


def test_review_sample_is_codes_only() -> None:
    with msr.SAMPLE.open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 140 and list(rows[0]) == ["code"]  # no group column to peek at
    assert len({r["code"] for r in rows}) == 140


def test_score_maps_retired_shelves(review_db, monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr(msr, "RETIRED", {"Old Namkeen": "Namkeen"})
    sample = tmp_path / "sample.csv"
    sample.write_text("code\n1\n")
    monkeypatch.setattr(msr, "SAMPLE", sample)
    golden = tmp_path / "g.csv"
    golden.write_text("code,expected_category,note,labelled_at\n1,Old Namkeen,,\n")
    assert msr.score(review_db, golden) is True


def test_podium_lists_ai_shelved_products_in_any_top_20() -> None:
    """Rule-placed products and AI-shelved ones outside every top 20 aren't listed."""
    con = duckdb.connect()
    con.sql("create schema gold")
    rows = [  # 25 rule-placed biscuits with middling values
        f"('{i:03d}', 'Biscuits', 'name_rule', 'b{i}', 400, 10, 2, 20, 300, 15)" for i in range(25)
    ]
    rows += [
        "('top', 'Biscuits', 'llm', 'Sugar-free', 400, 10, 2, 0, 300, 15)",  # wins the sugar sort
        "('mid', 'Biscuits', 'llm', 'Average', 420, 9, 1, 30, 400, 20)",  # last on every sort
    ]
    con.sql(
        "create table gold.gold_products as select *, false as is_incomplete, true as is_family_rep,"
        " []::varchar[] as dq_warnings, null::varchar as brand, null::varchar as ingredients_text"
        " from (values "
        + ", ".join(rows)
        + ") t(code, category, category_source, name, kcal_100g, protein_100g, fiber_100g,"
        " sugars_100g, sodium_mg_100g, fat_100g)"
    )
    assert [r[1] for r in con.sql(lsl.podium_sql()).fetchall()] == ["top"]
    # --all (top-20 audit, 10 Dec 2026): every podium product, whatever placed it; "mid" still
    # isn't on any podium (20 rule-placed biscuits beat it on every sort)
    every = {r[1] for r in con.sql(lsl.podium_sql(every_source=True)).fetchall()}
    assert "top" in every and "mid" not in every and "000" in every
