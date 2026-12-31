"""DESIGN.md §7 and §8 must describe the shelves and schema that really exist.

Both sections once listed 42 shelves and four sorts while the code had 58 and six. Interviewers read
this file, so the parts that can be compared with the code are compared here.
"""

from __future__ import annotations

import csv
import re

from tests.conftest import ROOT

DESIGN = (ROOT / "docs" / "DESIGN.md").read_text()
SEEDS = ROOT / "transform" / "seeds"


def section(number: int) -> str:
    return DESIGN.split(f"\n## {number}. ")[1].split(f"\n## {number + 1}. ")[0]


def test_shelf_table_matches_the_seed() -> None:
    with (SEEDS / "categories.csv").open() as f:
        shelves = [r for r in csv.DictReader(f) if r["is_family"] != "true"]
    expected = {
        (r["aisle"], r["category"] + (" (L)" if r["is_liquid"] == "true" else "")) for r in shelves
    }
    table = section(7).split("| Aisle | Categories |\n|---|---|\n")[1].split("\n\n")[0]
    documented = [
        (aisle, shelf)
        for aisle, names in (row.strip("| ").split(" | ") for row in table.splitlines())
        for shelf in names.split(" · ")
    ]
    assert len(documented) == len(set(documented))
    assert set(documented) == expected
    ranked = sum(r["default_sort"] != "" for r in shelves)
    assert f"There are {ranked} ranked shelves plus Other" in section(7)


def test_every_seed_is_described() -> None:
    described = set(re.findall(r"^\| `(\w+\.csv)` \|", section(7), flags=re.M))
    assert described == {p.name for p in SEEDS.glob("*.csv")}


def test_every_table_view_and_function_is_described() -> None:
    sql = (ROOT / "sql" / "schema.sql").read_text()
    created = re.findall(
        r"^create (?:or replace )?(table|view|function) (?:if not exists )?public\.(\w+)",
        sql,
        flags=re.M,
    )
    expected = {name + ("()" if kind == "function" else "") for kind, name in created}
    described = set(re.findall(r"^\| `(\w+(?:\(\))?)` \|", section(8), flags=re.M))
    assert described == expected
