"""M7a: the published Gold dataset - files, contract, determinism, and the release script."""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest
import yaml

from pipeline import publish_gold as pg
from tests.conftest import ROOT
from tests.test_etl_workflow import FAKE_GH

SCRIPT = ROOT / "scripts" / "gold_release.sh"


@pytest.fixture(scope="module")
def exported(
    built: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, dict]:
    out = tmp_path_factory.mktemp("gold")
    return out, pg.export(built[1], out, run_id="run-1", git_sha="abc")


def stem(manifest: dict) -> str:
    return next(iter(manifest["files"])).removesuffix(".parquet")


def gold(warehouse: Path, query: str) -> list[tuple]:
    with duckdb.connect(str(warehouse), read_only=True) as con:
        return con.sql(query).fetchall()


def test_files_rows_and_checksums_match_the_manifest(exported, built) -> None:
    out, manifest = exported
    s = stem(manifest)
    assert sorted(p.name for p in out.iterdir()) == sorted(
        [f"{s}.parquet", f"{s}.csv.gz", f"{s}.manifest.json", "DATASET.md"]
    )
    assert s == f"packcheck_gold_india_{manifest['snapshot']['snapshot_date']}"
    (gold_rows,) = gold(built[1], "select count(*) from gold.gold_products")[0]
    assert manifest["rows"] == gold_rows > 0
    for name, meta in manifest["files"].items():
        data = (out / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == meta["sha256"] and len(data) == meta["bytes"]
    on_disk = json.loads((out / f"{s}.manifest.json").read_text())
    assert on_disk == manifest
    assert manifest["license"] == "ODbL-1.0" and "Open Food Facts" in manifest["attribution"]
    assert (manifest["run_id"], manifest["git_sha"]) == ("run-1", "abc")


def test_parquet_schema_is_the_contract_in_order(exported) -> None:
    out, manifest = exported
    cols = gold_file_schema(out / f"{stem(manifest)}.parquet")
    assert cols == [(c.name, c.type) for c in pg.COLUMNS]
    assert manifest["columns"] == [{"name": c.name, "type": c.type} for c in pg.COLUMNS]


def gold_file_schema(path: Path) -> list[tuple[str, str]]:
    with duckdb.connect() as con:
        return [(r[0], r[1]) for r in con.sql(f"describe select * from '{path}'").fetchall()]


def test_every_gold_column_is_published_or_declared_internal(built) -> None:
    """A new Gold column must be a deliberate contract decision, never a silent leak or loss."""
    gold_cols = {
        r[0]
        for r in gold(
            built[1],
            "select column_name from information_schema.columns"
            " where table_schema = 'gold' and table_name = 'gold_products'",
        )
    }
    derived = {"off_url", "snapshot_date"}
    published = {c.name for c in pg.COLUMNS}
    assert gold_cols - pg.INTERNAL_COLUMNS == published - derived
    assert not published & pg.INTERNAL_COLUMNS


# Released contracts, frozen here. A released version's fingerprint must never change: a column
# change needs a NEW version (semver), added both to CONTRACT_FINGERPRINTS and to this dict.
RELEASED = {
    "1.0.0": "c77309b374e8693552db7c8cd13cf43daa9ffbe263f54478fcd9fbd8602bfa8f",
    "1.1.0": "19c6b1887b71283757a940f21068d501e7953b8f34802c2e3f72cc71c4f58376",  # M7c: + subtype
}


def test_contract_change_needs_a_new_schema_version() -> None:
    """Rename, retype, add or reorder a column and this fails until SCHEMA_VERSION is bumped:
    downstream code must never break silently, and a released version is never redefined."""
    assert pg.CONTRACT_FINGERPRINTS[pg.SCHEMA_VERSION] == pg.fingerprint()
    for version, fp in RELEASED.items():
        assert pg.CONTRACT_FINGERPRINTS[version] == fp, f"released contract {version} was edited"
    assert set(pg.CONTRACT_FINGERPRINTS) == set(RELEASED), "record the new version in RELEASED"


def test_derived_columns_never_shadow_a_gold_column(built) -> None:
    gold_cols = {
        r[0]
        for r in gold(
            built[1],
            "select column_name from information_schema.columns"
            " where table_schema = 'gold' and table_name = 'gold_products'",
        )
    }
    assert not {c.name for c in pg.COLUMNS if c.expr} & gold_cols


def test_stem_is_order_independent_and_splits_back_into_country_tags() -> None:
    a = pg.file_stem({"countries": "en:united-states,en:india", "snapshot_date": "2026-12-05"})
    b = pg.file_stem({"countries": "en:india, en:united-states", "snapshot_date": "2026-12-05"})
    assert a == b == "packcheck_gold_india+united-states_2026-12-05"


def test_same_warehouse_gives_byte_identical_files(exported, built, tmp_path: Path) -> None:
    out, manifest = exported
    again = pg.export(built[1], tmp_path, run_id="run-2", git_sha="def")
    for name, meta in manifest["files"].items():
        assert again["files"][name] == meta  # a re-run republishes nothing new
        assert (tmp_path / name).read_bytes() == (out / name).read_bytes()


def test_bytes_do_not_depend_on_the_machine_time_zone(exported, built, tmp_path: Path) -> None:
    """Review finding: the CSV wrote timestamps in the host's zone (IST on a Mac, UTC on CI)."""
    _, manifest = exported
    code = (
        "import sys; from pathlib import Path; from pipeline import publish_gold as pg; "
        "pg.export(Path(sys.argv[1]), Path(sys.argv[2]))"
    )
    env = {**os.environ, "TZ": "Asia/Kolkata"}
    subprocess.run(
        [sys.executable, "-c", code, str(built[1]), str(tmp_path)], env=env, check=True, cwd=ROOT
    )
    for name, meta in manifest["files"].items():
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == meta["sha256"], name
    with gzip.open(tmp_path / f"{stem(manifest)}.csv.gz", "rt", newline="") as f:
        stamps = [r["source_modified_at"] for r in csv.DictReader(f) if r["source_modified_at"]]
    assert stamps and all(s.endswith("+00") for s in stamps)


def test_an_export_replaces_older_ones_and_survives_quotes_in_the_path(built, tmp_path) -> None:
    out = tmp_path / "it's here"
    out.mkdir()
    (out / "packcheck_gold_india_2020-01-01.manifest.json").write_text("{}")  # stale export
    manifest = pg.export(built[1], out)
    assert sorted(p.name for p in out.glob("packcheck_gold_*")) == sorted(
        [*manifest["files"], f"{stem(manifest)}.manifest.json"]
    )


def test_missing_stays_missing_and_csv_mirrors_parquet(exported, built) -> None:
    out, manifest = exported
    s = stem(manifest)
    nulls = (
        "select count(*) filter (where sugars_100g is null), count(*) filter (where kcal_100g = 0)"
    )
    assert gold(built[1], f"{nulls} from gold.gold_products") == gold(
        built[1], f"{nulls} from '{out / (s + '.parquet')}'"
    )
    with gzip.open(out / f"{s}.csv.gz", "rt", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == manifest["rows"] and list(rows[0]) == [c.name for c in pg.COLUMNS]
    flagged = gold(
        built[1],
        "select code, array_to_string(unknown_flags, '|'), sugars_100g is null"
        " from gold.gold_products where len(unknown_flags) > 1 limit 1",
    )[0]
    row = next(r for r in rows if r["code"] == flagged[0])
    assert row["unknown_flags"] == flagged[1] and "|" in row["unknown_flags"]
    assert (row["sugars_100g"] == "") == flagged[2]  # NULL is an empty cell, never 0
    assert all(r["off_url"].endswith(r["code"]) for r in rows[:50])


def test_data_dictionary_is_generated_and_in_sync(exported) -> None:
    assert pg.DICTIONARY_DOC.read_text() == pg.dictionary_markdown(), (
        "run: uv run python -m pipeline.publish_gold --dictionary"
    )
    out, _ = exported
    assert (out / "DATASET.md").read_text() == pg.dictionary_markdown()
    for c in pg.COLUMNS:
        assert f"| `{c.name}` |" in pg.dictionary_markdown()


# --------------------------------------------------------------------------- gold_release.sh


@pytest.fixture
def gh(tmp_path: Path, exported) -> dict[str, str]:
    bin_dir, state, data = tmp_path / "bin", tmp_path / "releases", tmp_path / "data"
    bin_dir.mkdir()
    state.mkdir()
    shutil.copytree(exported[0], data / "gold")
    fake = bin_dir / "gh"
    fake.write_text(FAKE_GH)
    fake.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_GH_STATE": str(state),
        "PACKCHECK_DATA_DIR": str(data),
    }


def release(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), "upload"], env=env, capture_output=True, text=True, check=False
    )


def test_release_goes_to_the_month_and_to_a_stable_latest_link(gh, exported) -> None:
    _, manifest = exported
    s, day = stem(manifest), manifest["snapshot"]["snapshot_date"]
    out = release(gh)
    assert out.returncode == 0, out.stderr
    state = Path(gh["FAKE_GH_STATE"])
    month = sorted(p.name for p in (state / f"gold-{day[:7]}").iterdir())
    assert month == sorted([f"{s}.parquet", f"{s}.csv.gz", f"{s}.manifest.json", "DATASET.md"])
    latest = state / "gold-latest"
    assert sorted(p.name for p in latest.iterdir()) == sorted(
        [f"packcheck_gold_india_latest.{x}" for x in ("parquet", "csv.gz", "manifest.json")]
        + ["DATASET.md"]
    )
    assert (latest / "packcheck_gold_india_latest.parquet").read_bytes() == (
        Path(gh["PACKCHECK_DATA_DIR"], "gold", f"{s}.parquet").read_bytes()
    )
    assert release(gh).returncode == 0  # a re-run replaces with identical bytes


def test_release_refuses_a_file_that_does_not_match_its_manifest(gh, exported) -> None:
    parquet = Path(gh["PACKCHECK_DATA_DIR"], "gold", f"{stem(exported[1])}.parquet")
    parquet.write_bytes(parquet.read_bytes() + b"x")
    out = release(gh)
    assert out.returncode != 0 and "does not match the sha256" in out.stderr
    assert not Path(gh["FAKE_GH_STATE"], "gold-latest").exists()


def test_release_refuses_a_truncated_manifest(gh, exported) -> None:
    """Review finding: a manifest that failed to parse verified nothing, and uploaded anyway."""
    m = Path(gh["PACKCHECK_DATA_DIR"], "gold", f"{stem(exported[1])}.manifest.json")
    m.write_text('{"files": ')
    out = release(gh)
    assert out.returncode != 0 and "cannot read" in out.stderr
    assert not any(Path(gh["FAKE_GH_STATE"]).iterdir())  # no release created, nothing uploaded


def test_release_refuses_two_exports_at_once(gh, exported) -> None:
    gold_dir = Path(gh["PACKCHECK_DATA_DIR"], "gold")
    (gold_dir / "packcheck_gold_india_2020-01-01.manifest.json").write_text("{}")
    out = release(gh)
    assert out.returncode != 0 and "release one run at a time" in out.stderr


def test_release_uploads_each_manifest_after_its_files(gh) -> None:
    assert release(gh).returncode == 0
    log = Path(gh["FAKE_GH_STATE"], "calls.log").read_text().splitlines()
    for tag in {line.split()[2] for line in log if line.startswith("release upload")}:
        uploads = [line.split()[3] for line in log if line.startswith(f"release upload {tag} ")]
        assert uploads[-1].endswith(".manifest.json"), uploads


def test_release_with_nothing_exported_is_a_no_op(gh) -> None:
    shutil.rmtree(Path(gh["PACKCHECK_DATA_DIR"], "gold"))
    out = release(gh)
    assert out.returncode == 0 and "no Gold export" in out.stdout


def test_etl_releases_only_what_went_live() -> None:
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "etl.yml").read_text())["jobs"]["etl"][
        "steps"
    ]
    names = [s.get("name") for s in steps]
    rel = steps[names.index("Release Gold dataset")]
    assert names.index("Run pipeline") < names.index("Release Gold dataset")
    assert "if" not in rel  # default success(): a red pipeline step never releases
    assert '!= "published"' in rel["run"] and "gold_release.sh upload" in rel["run"]
    assert "secrets." not in str(rel)
