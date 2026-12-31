"""M4 Write-Audit-Publish against a real Postgres, fed by the real pipeline on the fixture.

One session warehouse is built the production way (extract the fixture TSV -> dbt build via
pipeline.run.dbt_build). Each test copies it and edits the copy with SQL to stage exactly the
fault it needs: a duplicate barcode, a missing shelf, a dropped product, a newer snapshot day.
"""

from __future__ import annotations

import gzip
import shutil
import subprocess
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import duckdb
import psycopg
import pytest

from pipeline import download, load, run
from pipeline.config import Settings
from tests.conftest import FIXTURE_TSV, ROOT

ROLES_SHIM = (ROOT / "tests" / "sql" / "supabase_roles.sql").read_text()
NEXT_DAY = "update silver.silver_source_snapshot set snapshot_date = snapshot_date + {n}"


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, min_source_rows=100)  # fixture: a few hundred rows


@pytest.fixture
def db(fresh_db: str) -> Iterator[str]:
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute(ROLES_SHIM)
        load.apply_schema(conn)
    yield fresh_db


@pytest.fixture
def wh(built: tuple[Path, Path], tmp_path: Path) -> Path:
    """A private, editable copy of the session warehouse."""
    copy = tmp_path / "wh.duckdb"
    shutil.copy(built[1], copy)
    return copy


def edit(warehouse: Path, *statements: str) -> Path:
    with duckdb.connect(str(warehouse)) as con:
        for s in statements:
            con.execute(s)
    return warehouse


def variant(src: Path, tmp_path: Path, name: str, *statements: str) -> Path:
    """A separate edited copy, for a second snapshot in the same test."""
    dst = tmp_path / f"{name}.duckdb"
    shutil.copy(src, dst)
    return edit(dst, *statements)


def snapshot_day(warehouse: Path) -> Any:
    with duckdb.connect(str(warehouse), read_only=True) as con:
        return con.sql("select snapshot_date from silver.silver_source_snapshot").fetchall()[0][0]


def wh_scalar(warehouse: Path, query: str) -> Any:
    with duckdb.connect(str(warehouse), read_only=True) as con:
        return con.sql(query).fetchall()[0][0]


def publish_run(
    db: str, warehouse: Path, settings: Settings, **kw: Any
) -> tuple[str, load.LoadOutcome]:
    """What pipeline.run does after dbt: lock, open the run row, Write-Audit-Publish."""
    import uuid

    run_id = str(uuid.uuid4())
    kw.setdefault("today", snapshot_day(warehouse))
    # a non-UTC session: every date the loader writes or reports must still be right
    with psycopg.connect(db, autocommit=True, options="-c timezone=America/Los_Angeles") as conn:
        load.acquire_lock(conn)
        load.start_run(conn, run_id, settings.countries, "test-sha")
        return run_id, load.load_warehouse(conn, run_id, warehouse, settings, **kw)


def q(db: str, query: str, params: Any = ()) -> list[tuple]:
    # dates are read with "at time zone 'utc'" in SQL: seen_at is midnight UTC, and the session
    # zone comes from the machine (PGTZ), so a bare ::date would shift a day west of UTC
    with psycopg.connect(db) as conn:
        return conn.execute(query, params).fetchall()


def checks(db: str, run_id: str) -> dict[str, str]:
    return dict(q(db, "select check_name, status from dq_results where run_id = %s", [run_id]))


def run_row(db: str, run_id: str) -> dict[str, Any]:
    with psycopg.connect(db) as conn:
        cur = conn.execute("select * from etl_runs where run_id = %s", [run_id])
        return dict(zip([d.name for d in cur.description], cur.fetchone(), strict=True))


def physical(db: str, table: str = "products") -> dict[str, tuple]:
    """code -> (xmin, every column): xmin changes whenever Postgres writes a new row version."""
    key = "code" if table == "products" else "category"
    rows = q(db, f"select {key}, xmin::text, t::text from public.{table} t")
    return {r[0]: r[1:] for r in rows}


# --------------------------------------------------------------------------- happy path


def test_first_publish_loads_everything(db: str, wh: Path, settings: Settings) -> None:
    run_id, out = publish_run(db, wh, settings)
    gold_n = wh_scalar(wh, "select count(*) from gold.gold_products")
    assert out.status == "published"
    assert out.stats == load.PublishStats(gold_n, gold_n, 0, 0)
    assert q(db, "select count(*), bool_and(is_active) from products") == [(gold_n, True)]
    assert q(db, "select count(*) from categories")[0][0] == wh_scalar(
        wh,
        "select count(*) from ref.categories where not is_family",  # families: never published
    )
    r = run_row(db, run_id)
    assert r["status"] == "published" and r["finished_at"] is not None
    assert r["rows_rejected"] == wh_scalar(wh, "select count(*) from silver.silver_rejects")
    assert r["source_snapshot"].endswith("_raw_" + str(snapshot_day(wh)))
    assert r["source_sha256"] and len(r["source_sha256"]) == 64
    # every rejected product is kept with its reason and the raw row
    assert (
        q(db, "select count(*) from rejected_records where run_id = %s", [run_id])[0][0]
        == (r["rows_rejected"])
    )
    assert set(checks(db, run_id)) == {
        "source_volume",
        "row_count_delta",
        "pk_unique_not_null",
        "required_not_null",
        "taxonomy_coverage",
        "category_known",
        "incomplete_rate_shift",
        "source_freshness",
        "numeric_cast_failures",
        "snapshot_not_older",
        "constraints_ok",
    }
    seen = q(
        db,
        "select distinct (first_seen_at at time zone 'utc')::date, (last_seen_at at time zone 'utc')::date from products",
    )
    assert seen == [(snapshot_day(wh), snapshot_day(wh))]


def test_published_values_round_trip(db: str, wh: Path, settings: Settings) -> None:
    """Every column of every row survives DuckDB -> COPY -> Postgres: arrays (empty ones too),
    NULLs, numbers, booleans and timestamps."""
    publish_run(db, wh, settings)
    with duckdb.connect(str(wh), read_only=True) as con:
        rel = con.sql("select * from gold.gold_products limit 0")
        types = dict(zip(rel.columns, map(str, rel.types), strict=True))
        duck = [f"epoch({c})" if "TIME" in t else f'"{c}"' for c, t in types.items()]
        gold = con.sql(f"select {', '.join(duck)} from gold.gold_products").fetchall()
    pg_expr = [
        f"extract(epoch from {c})::float8"
        if "TIME" in t
        else f"{c}::float8"
        if t == "DOUBLE"
        else c
        for c, t in types.items()
    ]
    pg = q(db, f"select {', '.join(pg_expr)} from products")
    assert sorted(pg, key=str) == sorted(gold, key=str)
    assert any(r[list(types).index("red_flags")] == [] for r in pg)  # empty arrays stay empty


def test_rerun_of_same_snapshot_writes_nothing(db: str, wh: Path, settings: Settings) -> None:
    publish_run(db, wh, settings)
    before, cats = physical(db), physical(db, "categories")
    run_id, out = publish_run(db, wh, settings)
    assert out.status == "published"
    assert (out.stats.inserted, out.stats.updated, out.stats.deactivated) == (0, 0, 0)
    assert physical(db) == before  # same xmin: not one row version written
    assert physical(db, "categories") == cats
    r = run_row(db, run_id)
    assert (r["rows_inserted"], r["rows_updated"], r["rows_deactivated"]) == (0, 0, 0)


# --------------------------------------------------------------------------- daily changes


def test_next_day_updates_only_changed_rows(
    db: str, wh: Path, settings: Settings, tmp_path: Path
) -> None:
    publish_run(db, wh, settings)
    target = wh_scalar(
        wh, "select min(code) from gold.gold_products where protein_100g is not null"
    )
    before = dict(q(db, "select code, updated_at from products"))
    day2 = variant(
        wh,
        tmp_path,
        "day2",
        NEXT_DAY.format(n=1),
        f"update gold.gold_products set protein_100g = protein_100g + 1, row_hash = 'changed'"
        f" where code = '{target}'",
    )
    _, out = publish_run(db, day2, settings)
    assert (out.stats.inserted, out.stats.updated, out.stats.deactivated) == (0, 1, 0)
    after = dict(q(db, "select code, updated_at from products"))
    assert [c for c in after if after[c] != before[c]] == [target]
    assert q(db, "select distinct (last_seen_at at time zone 'utc')::date from products") == [
        (snapshot_day(day2),)
    ]
    assert q(db, "select distinct (first_seen_at at time zone 'utc')::date from products") == [
        (snapshot_day(wh),)
    ]


def test_missing_product_is_soft_deleted_then_reactivated(
    db: str, wh: Path, settings: Settings, tmp_path: Path
) -> None:
    publish_run(db, wh, settings)
    gone = wh_scalar(wh, "select max(code) from gold.gold_products")
    day2 = variant(
        wh,
        tmp_path,
        "day2",
        NEXT_DAY.format(n=1),
        f"delete from gold.gold_products where code = '{gone}'",
    )
    _, out = publish_run(db, day2, settings)
    assert out.stats.deactivated == 1
    row = q(
        db,
        "select is_active, (last_seen_at at time zone 'utc')::date from products where code = %s",
        [gone],
    )
    assert row == [(False, snapshot_day(wh))]  # kept, and remembers when it was last seen

    day3 = variant(wh, tmp_path, "day3", NEXT_DAY.format(n=2))
    _, out = publish_run(db, day3, settings)
    assert (out.stats.updated, out.stats.deactivated) == (1, 0)  # reactivated counts as updated
    assert q(db, "select is_active from products where code = %s", [gone]) == [(True,)]


def test_categories_follow_the_seed(db: str, wh: Path, settings: Settings, tmp_path: Path) -> None:
    """A retired shelf disappears; two shelves can swap display_order in one publish."""
    retired = "Retired Shelf"
    day1 = variant(
        wh,
        tmp_path,
        "day1",
        "insert into ref.categories (category, aisle, is_liquid,"
        f" display_order) values ('{retired}', 'Other', false, 9999)",
    )
    publish_run(db, day1, settings)
    assert retired in dict(q(db, "select category, display_order from categories"))
    a, b = q(db, "select category, display_order from categories order by display_order limit 2")
    day2 = variant(
        wh,
        tmp_path,
        "day2",
        NEXT_DAY.format(n=1),
        f"update ref.categories set display_order = {b[1]} where category = '{a[0]}'",
        f"update ref.categories set display_order = {a[1]} where category = '{b[0]}'",
    )
    _, out = publish_run(db, day2, settings)
    assert out.status == "published"
    orders = dict(q(db, "select category, display_order from categories"))
    assert retired not in orders and (orders[a[0]], orders[b[0]]) == (b[1], a[1])


# --------------------------------------------------------------------------- audit gates


def test_failed_gate_leaves_live_data_untouched(
    db: str, wh: Path, settings: Settings, tmp_path: Path
) -> None:
    publish_run(db, wh, settings)
    live, cats = physical(db), physical(db, "categories")
    bad = variant(
        wh,
        tmp_path,
        "bad",
        NEXT_DAY.format(n=1),
        "update gold.gold_products set category = null"
        " where code = (select min(code) from gold.gold_products)",
        "update gold.gold_products set protein_100g = 99",  # would change every row if published
    )
    run_id, out = publish_run(db, bad, settings)
    assert out.status == "failed_audit" and out.stats is None
    assert checks(db, run_id)["taxonomy_coverage"] == "fail"
    assert physical(db) == live and physical(db, "categories") == cats
    r = run_row(db, run_id)
    assert r["status"] == "failed_audit" and r["rows_published"] is None
    # the bad rows stay in staging, so the failure can be inspected
    assert q(db, "select count(*) from products_staging where category is null") == [(1,)]


FIRST_CODE = "(select min(code) from gold.gold_products)"


@pytest.mark.parametrize(
    ("gate", "statements"),
    [
        (
            "pk_unique_not_null",
            [
                "insert into gold.gold_products select * from gold.gold_products"
                " order by code limit 1"
            ],
        ),
        (
            "pk_unique_not_null",
            [f"update gold.gold_products set code = null where code = {FIRST_CODE}"],
        ),
        (
            "required_not_null",
            [f"update gold.gold_products set name = null where code = {FIRST_CODE}"],
        ),
        (
            "required_not_null",
            [f"update gold.gold_products set row_hash = null where code = {FIRST_CODE}"],
        ),
        (
            "taxonomy_coverage",
            [f"update gold.gold_products set aisle = null where code = {FIRST_CODE}"],
        ),
        (
            "category_known",
            [
                f"update gold.gold_products set category = 'Imaginary Shelf' where code = {FIRST_CODE}"
            ],
        ),
        (
            "constraints_ok",
            [f"update gold.gold_products set nova_group = 7 where code = {FIRST_CODE}"],
        ),
        (
            "constraints_ok",
            [f"update gold.gold_products set category_source = 'guess' where code = {FIRST_CODE}"],
        ),
        ("constraints_ok", ["update ref.categories set display_order = 1"]),
        ("constraints_ok", ["update ref.categories set default_sort = 'price_asc'"]),
        (
            "numeric_cast_failures",
            [
                "update silver.silver_cast_failures set failed_casts = non_empty_cells, example = '12g'"
                " where source_column = 'proteins_100g'"
            ],
        ),
    ],
)
def test_gate_fails(
    db: str, wh: Path, settings: Settings, gate: str, statements: list[str]
) -> None:
    run_id, out = publish_run(db, edit(wh, *statements), settings)
    assert out.status == "failed_audit"
    assert checks(db, run_id)[gate] == "fail"
    assert q(db, "select count(*) from products") == [(0,)]


def test_source_volume_gate(db: str, wh: Path) -> None:
    run_id, out = publish_run(db, wh, Settings(min_source_rows=10_000))
    assert out.status == "failed_audit" and checks(db, run_id)["source_volume"] == "fail"


def test_a_few_cast_failures_only_warn(db: str, wh: Path, settings: Settings) -> None:
    edit(
        wh,
        "update silver.silver_cast_failures set failed_casts = 1, example = '12g'"
        " where source_column = 'proteins_100g' and non_empty_cells > 100",
    )
    run_id, out = publish_run(db, wh, settings)
    assert out.status == "published" and checks(db, run_id)["numeric_cast_failures"] == "warn"


def test_stale_snapshot_warns_but_publishes(db: str, wh: Path, settings: Settings) -> None:
    run_id, out = publish_run(db, wh, settings, today=snapshot_day(wh) + timedelta(days=3))
    assert out.status == "published" and checks(db, run_id)["source_freshness"] == "warn"


@pytest.mark.parametrize(("drop_pct", "expected"), [(10, "pass"), (30, "fail")])
def test_row_count_delta(
    db: str, wh: Path, settings: Settings, tmp_path: Path, drop_pct: int, expected: str
) -> None:
    publish_run(db, wh, settings)
    day2 = variant(
        wh,
        tmp_path,
        "day2",
        NEXT_DAY.format(n=1),
        f"delete from gold.gold_products where hash(code) % 100 < {drop_pct}",
    )
    run_id, out = publish_run(db, day2, settings)
    assert checks(db, run_id)["row_count_delta"] == expected
    assert out.status == ("published" if expected == "pass" else "failed_audit")
    if expected == "fail":  # OFF really did drop rows: the operator can accept it, visibly
        run_id, out = publish_run(db, day2, settings, accept_row_delta=True)
        assert out.status == "published" and checks(db, run_id)["row_count_delta"] == "warn"


def test_incomplete_rate_shift_warns(db: str, wh: Path, settings: Settings, tmp_path: Path) -> None:
    publish_run(db, wh, settings)
    shelf = wh_scalar(
        wh,
        "select category from gold.gold_products group by 1 having count(*) >= 20"
        " order by avg(is_incomplete::int), 1 limit 1",
    )
    day2 = variant(
        wh,
        tmp_path,
        "day2",
        NEXT_DAY.format(n=1),
        f"update gold.gold_products set is_incomplete = true where category = '{shelf}'",
    )
    run_id, out = publish_run(db, day2, settings)
    assert checks(db, run_id)["incomplete_rate_shift"] == "warn"
    assert out.status == "published"  # a warning is shown, not enforced


def test_older_snapshot_needs_explicit_rollback(
    db: str, wh: Path, settings: Settings, tmp_path: Path
) -> None:
    changed = wh_scalar(wh, "select min(code) from gold.gold_products")
    newer = variant(
        wh,
        tmp_path,
        "newer",
        NEXT_DAY.format(n=1),
        f"update gold.gold_products set row_hash = 'newer' where code = '{changed}'",
    )
    publish_run(db, newer, settings)
    run_id, out = publish_run(db, wh, settings)
    assert out.status == "failed_audit" and checks(db, run_id)["snapshot_not_older"] == "fail"
    run_id, out = publish_run(db, wh, settings, allow_older=True)
    assert out.status == "published" and checks(db, run_id)["snapshot_not_older"] == "warn"
    # the rolled-back row gets the old content, but last_seen_at never moves backwards
    assert q(
        db,
        "select row_hash <> 'newer', (last_seen_at at time zone 'utc')::date from products where code = %s",
        [changed],
    ) == [(True, snapshot_day(newer))]
    assert q(db, "select distinct (last_seen_at at time zone 'utc')::date from products") == [
        (snapshot_day(newer),)
    ]


# --------------------------------------------------------------------------- run bookkeeping


def test_one_run_at_a_time(db: str) -> None:
    with psycopg.connect(db, autocommit=True) as a, psycopg.connect(db, autocommit=True) as b:
        load.acquire_lock(a)
        with pytest.raises(load.RunInProgressError):
            load.acquire_lock(b)


def test_orphaned_running_row_is_marked_error(db: str, wh: Path, settings: Settings) -> None:
    q_exec(
        db,
        "insert into etl_runs (run_id, started_at, status)"
        " values ('00000000-0000-0000-0000-000000000001', now(), 'running')",
    )
    publish_run(db, wh, settings)
    assert q(
        db, "select status from etl_runs where run_id = '00000000-0000-0000-0000-000000000001'"
    ) == [("error",)]


def test_rejected_records_keep_the_last_14_runs(db: str, wh: Path, settings: Settings) -> None:
    for i in range(load.REJECT_RETENTION_RUNS):
        rid = f"00000000-0000-0000-0000-{i:012d}"
        q_exec(
            db,
            "insert into etl_runs (run_id, started_at, status) values"
            f" ('{rid}', now() - interval '{30 - i} days', 'published')",
        )
        q_exec(db, f"insert into rejected_records (run_id, reason) values ('{rid}', 'old')")
    run_id, _ = publish_run(db, wh, settings)
    kept = {r[0] for r in q(db, "select distinct run_id::text from rejected_records")}
    assert len(kept) == load.REJECT_RETENTION_RUNS and run_id in kept
    assert "00000000-0000-0000-0000-000000000000" not in kept  # the oldest went


def test_schema_drift_is_an_error(db: str, wh: Path, settings: Settings) -> None:
    edit(wh, "alter table gold.gold_products add column surprise integer")
    with pytest.raises(load.SchemaDriftError, match="surprise"):
        publish_run(db, wh, settings)


def q_exec(db: str, statement: str) -> None:
    with psycopg.connect(db, autocommit=True) as conn:
        conn.execute(statement)


# --------------------------------------------------------------------------- pipeline.run


def test_run_end_to_end_then_noop(db: str, built: tuple[Path, Path], settings: Settings) -> None:
    bronze, _ = built
    today = snapshot_day(built[1])
    _, first = run.run(settings, db, snapshot=bronze, today=today)
    run_id, second = run.run(settings, db, snapshot=bronze, today=today)
    assert first.status == second.status == "published"
    assert first.stats.inserted > 0 and second.stats.inserted == second.stats.updated == 0
    assert checks(db, run_id)["dbt_tests"] == "pass"


def test_run_records_errors(db: str, settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run.run(settings, db, snapshot=tmp_path / "missing.parquet")
    assert q(db, "select status, finished_at is not null from etl_runs") == [("error", True)]


def test_failing_dbt_test_blocks_the_load(
    db: str, settings: Settings, built: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    verdict = load.Check("dbt_tests", "fail", 1, 0, "assert_golden_set_precision")
    monkeypatch.setattr(run, "dbt_build", lambda *_: verdict)
    monkeypatch.setattr(load, "load_warehouse", lambda *a, **k: pytest.fail("must not load"))
    run_id, out = run.run(settings, db, snapshot=built[0])
    assert out.status == "failed_audit"
    assert checks(db, run_id) == {"dbt_tests": "fail"}


def _results(*nodes: tuple[str, str]) -> dict[str, Any]:
    return {"results": [{"unique_id": u, "status": s} for u, s in nodes]}


@pytest.mark.parametrize(
    ("nodes", "status"),
    [
        ([("model.packcheck.gold_products", "success"), ("test.packcheck.t1.x", "pass")], "pass"),
        ([("test.packcheck.t1.x", "warn")], "warn"),
        # a failing test skips downstream models: still a data verdict, not a broken build
        (
            [
                ("test.packcheck.assert_golden_set_precision", "fail"),
                ("model.packcheck.gold_products", "skipped"),
            ],
            "fail",
        ),
    ],
)
def test_dbt_check_verdicts(nodes: list[tuple[str, str]], status: str) -> None:
    assert run.dbt_check(_results(*nodes)).status == status


@pytest.mark.parametrize(
    "nodes",
    [[("model.packcheck.gold_products", "error")], [("model.packcheck.gold_products", "skipped")]],
)
def test_dbt_check_broken_build_raises(nodes: list[tuple[str, str]]) -> None:
    with pytest.raises(run.DbtBuildError):
        run.dbt_check(_results(*nodes))


def test_crash_mid_publish_rolls_everything_back(
    db: str, wh: Path, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Products are upserted, then the categories step dies: users must still see day 1 only."""
    publish_run(db, wh, settings)
    live, cats = physical(db), physical(db, "categories")
    day2 = variant(
        wh,
        tmp_path,
        "day2",
        NEXT_DAY.format(n=1),
        "update gold.gold_products set protein_100g = 99, row_hash = 'day2'",
    )

    def boom(*_: Any) -> None:
        raise RuntimeError("runner killed mid-publish")

    monkeypatch.setattr(load, "publish_categories", boom)
    with pytest.raises(RuntimeError):
        publish_run(db, day2, settings)
    assert physical(db) == live and physical(db, "categories") == cats
    assert q(db, "select count(*) from etl_runs where status = 'published'") == [(1,)]


def test_dbt_check_refuses_a_build_without_tests() -> None:
    with pytest.raises(run.DbtBuildError, match="no data tests"):
        run.dbt_check(_results(("model.packcheck.gold_products", "success")))


# --------------------------------------------------------------------------- M5: skip unchanged


class FakeOFF:
    """Stands in for the OFF server: HEAD returns `version`; GET writes the gzipped fixture."""

    def __init__(self, version: str) -> None:
        self.version, self.gets = version, 0

    def head(self, _url: str) -> download.Remote:
        return download.Remote(self.version, 123)

    def download(self, _url: str, dest: Path, **_: Any) -> download.Download:
        self.gets += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(gzip.compress(FIXTURE_TSV.read_bytes(), mtime=0))  # same bytes each GET
        return download.Download(dest, self.version, dest.stat().st_size, 1.5)


@pytest.fixture
def off(monkeypatch: pytest.MonkeyPatch) -> FakeOFF:
    fake = FakeOFF('"v1"')
    monkeypatch.setattr(download, "head", fake.head)
    monkeypatch.setattr(download, "download", fake.download)
    return fake


def test_unchanged_export_is_skipped_without_downloading(
    db: str, settings: Settings, off: FakeOFF, built: tuple[Path, Path]
) -> None:
    today = snapshot_day(built[1])
    _, first = run.run(settings, db, fetch=True, today=today)
    assert first.status == "published" and off.gets == 1
    live = physical(db)
    run_id, second = run.run(settings, db, fetch=True, today=today)
    assert second.status == "skipped_unchanged" and off.gets == 1  # no second download
    assert physical(db) == live
    r = run_row(db, run_id)
    assert (r["status"], r["source_etag"], r["finished_at"] is not None) == (
        "skipped_unchanged",
        '"v1"',
        True,
    )
    assert checks(db, run_id) == {"source_freshness": "pass"}  # only the stall check ran


def test_download_is_measured(db: str, settings: Settings, off: FakeOFF) -> None:
    run_id, _ = run.run(settings, db, fetch=True, today=None)
    r = run_row(db, run_id)
    assert r["source_etag"] == '"v1"' and r["source_bytes"] > 0 and r["download_seconds"] == 1.5


@pytest.mark.parametrize(
    ("history", "force", "downloads"),
    [
        ([], False, True),  # first run ever
        ([("published", '"v0"')], False, True),  # OFF published a new export
        ([("published", '"v1"')], True, True),  # forced
        # last attempt at v1 failed: retry it (the fix may be in our code)
        ([("published", '"v0"'), ("failed_audit", '"v1"')], False, True),
        ([("published", '"v1"'), ("error", '"v2"')], False, False),  # v1 is still live
    ],
)
def test_skip_compares_with_the_last_published_export(
    db: str,
    settings: Settings,
    off: FakeOFF,
    monkeypatch: pytest.MonkeyPatch,
    history: list[tuple[str, str]],
    force: bool,
    downloads: bool,
) -> None:
    for i, (status, etag) in enumerate(history):
        q_exec(
            db,
            "insert into etl_runs (run_id, started_at, finished_at, status, source_etag, git_sha)"
            f" values (gen_random_uuid(), now() - interval '{10 - i} hours',"
            f" now() - interval '{10 - i} hours', '{status}', '{etag}', '{run.git_sha()}')",
        )

    def stop(*_: Any, **__: Any) -> None:
        raise RuntimeError("download started")

    monkeypatch.setattr(download, "download", stop)
    if downloads:
        with pytest.raises(RuntimeError, match="download started"):
            run.run(settings, db, fetch=True, force=force)
    else:
        assert run.run(settings, db, fetch=True)[1].status == "skipped_unchanged"


def test_changed_pipeline_code_reloads_an_unchanged_export(
    db: str,
    settings: Settings,
    off: FakeOFF,
    built: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """9 Dec 2026: merged code waited behind an unchanged export until someone forced a run."""
    today = snapshot_day(built[1])
    run.run(settings, db, fetch=True, today=today)
    monkeypatch.setattr(run, "pipeline_changed_since", lambda sha: sha == run.git_sha())
    _, rebuilt = run.run(settings, db, fetch=True, today=today)
    assert rebuilt.status == "published" and off.gets == 2
    assert rebuilt.stats.inserted == rebuilt.stats.updated == 0  # same data: nothing rewritten


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], str]:
    """A throwaway git repo standing in for ROOT; call it with a path to commit a change there."""
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        cmd = ["git", *who, "-c", "commit.gpgsign=false", *args]
        out = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=True)
        return out.stdout.strip()

    def commit(path: str) -> str:
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(file.read_text() + "x" if file.exists() else "x")
        git("add", "-A")
        git("commit", "-qm", path)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    monkeypatch.setattr(run, "ROOT", root)
    return commit


@pytest.mark.parametrize(
    ("path", "changed"),
    [
        ("pipeline/load.py", True),
        ("transform/seeds/categories.csv", True),
        ("sql/schema.sql", True),
        ("uv.lock", True),
        ("web/src/main.js", False),
        ("docs/DESIGN.md", False),
    ],
)
def test_only_pipeline_paths_count_as_a_code_change(
    repo: Callable[[str], str], path: str, changed: bool
) -> None:
    before = repo("README.md")
    assert run.pipeline_changed_since(before) is False
    repo(path)
    assert run.pipeline_changed_since(before) is changed


@pytest.mark.parametrize("sha", [None, "", "0" * 40])
def test_an_unknown_commit_counts_as_changed(repo: Callable[[str], str], sha: str | None) -> None:
    repo("README.md")
    assert run.pipeline_changed_since(sha) is True


def test_a_stalled_export_turns_the_skip_red(
    db: str, settings: Settings, off: FakeOFF, built: tuple[Path, Path]
) -> None:
    """OFF stops publishing: day 1-3 are quiet skips, day 4 must email someone."""
    day0 = snapshot_day(built[1])
    run.run(settings, db, fetch=True, today=day0)
    _, quiet = run.run(settings, db, fetch=True, today=day0 + timedelta(days=run.STALL_DAYS))
    assert quiet.status == "skipped_unchanged" and run.exit_code(quiet) == 0
    run_id, stalled = run.run(
        settings, db, fetch=True, today=day0 + timedelta(days=run.STALL_DAYS + 1)
    )
    assert stalled.status == "skipped_unchanged" and run.exit_code(stalled) == 1
    assert checks(db, run_id) == {"source_freshness": "fail"}


def test_a_rollback_is_not_undone_by_the_next_daily_run(
    db: str, settings: Settings, off: FakeOFF, built: tuple[Path, Path], tmp_path: Path
) -> None:
    bronze, wh_path = built
    day0 = snapshot_day(wh_path)
    _, first = run.run(settings, db, fetch=True, today=day0)  # today's (bad) export, v1
    assert first.status == "published"
    # roll back to the same Bronze (stands in for an older good one): pins v1 as handled
    rb_id, rollback = run.run(settings, db, snapshot=bronze, allow_older=True, today=day0)
    assert rollback.status == "published" and run_row(db, rb_id)["source_etag"] == '"v1"'
    _, next_day = run.run(settings, db, fetch=True, today=day0)
    assert next_day.status == "skipped_unchanged" and off.gets == 1  # v1 not reloaded
    off.version = '"v2"'  # OFF publishes a new export: loaded as usual
    _, later = run.run(settings, db, fetch=True, today=day0)
    assert later.status == "published" and off.gets == 2


@pytest.mark.parametrize(
    ("status", "check_status", "code"),
    [
        ("published", "pass", 0),
        ("published", "warn", 0),
        ("skipped_unchanged", "pass", 0),
        ("skipped_unchanged", "fail", 1),
        ("failed_audit", "fail", 1),
    ],
)
def test_exit_code_is_the_red_green_contract(status: str, check_status: str, code: int) -> None:
    outcome = load.LoadOutcome(status, (load.Check("x", check_status),), None)
    assert run.exit_code(outcome) == code


def test_db_connection_survives_idle_stages() -> None:
    """Azure NAT drops idle TCP after ~4 min; download + extract + dbt idle the connection."""
    opts = run.CONNECT_OPTIONS
    assert opts["keepalives"] == 1 and opts["keepalives_idle"] < 240
    assert opts["connect_timeout"] > 0
