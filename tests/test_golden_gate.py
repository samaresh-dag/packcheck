"""The golden-set gate: strict on the frozen fixture, tolerant of a few OFF deletions on real data."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest

from tests.conftest import ROOT

GATE, PRESENCE = "assert_golden_set_precision", "assert_golden_holdout_present"


def verdicts(
    built: tuple[Path, Path], tmp_path: Path, *, missing: int, real_size: bool
) -> dict[str, str]:
    """{test: status} after dropping `missing` holdout products from a copy of the warehouse."""
    bronze, source = built
    warehouse = tmp_path / "gate.duckdb"
    shutil.copy(source, warehouse)
    with duckdb.connect(str(warehouse)) as con:
        con.execute(
            "delete from gold.gold_products where code in (select code from ref.golden_categories"
            f" where label_set = 'holdout' order by code limit {missing})"
        )
        if real_size:  # the gate tells a real snapshot from the fixture by its row count
            con.execute(
                "insert into silver.silver_products select s.* replace (s.code || '-' || i as code)"
                " from silver.silver_products as s cross join range(20) as t (i)"
            )
    target = tmp_path / "target"
    env = {
        **os.environ,
        "PACKCHECK_BRONZE_PATH": str(bronze),
        "PACKCHECK_DUCKDB_PATH": str(warehouse),
    }
    proc = subprocess.run(
        [ROOT / "scripts" / "dbt.sh", "test", "--target-path", target, "--select", GATE, PRESENCE],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    results = target / "run_results.json"
    assert results.exists(), proc.stdout[-3000:]
    nodes = json.loads(results.read_text())["results"]
    return {r["unique_id"].split(".")[2]: r["status"] for r in nodes}


@pytest.mark.parametrize(
    ("missing", "real_size", "gate", "presence"),
    [
        (1, False, "fail", "pass"),  # the fixture is frozen: a missing product is our bug
        (5, True, "pass", "warn"),  # OFF volunteers deleted a few: publish, but say so
        (6, True, "fail", "warn"),  # too many to still trust the sample
        (10_000, True, "fail", "warn"),  # all gone: the gate must not pass by measuring nothing
    ],
)
def test_missing_holdout_products(
    built: tuple[Path, Path],
    tmp_path: Path,
    missing: int,
    real_size: bool,
    gate: str,
    presence: str,
) -> None:
    got = verdicts(built, tmp_path, missing=missing, real_size=real_size)
    assert got == {GATE: gate, PRESENCE: presence}
