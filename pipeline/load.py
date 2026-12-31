"""Write-Audit-Publish: Gold (DuckDB) -> products_staging -> audit gates -> products (DESIGN §9).

WRITE   truncate + COPY Gold into products_staging (no constraints, so bad rows land).
AUDIT   gates run against staging; results go to dq_results, rejects to rejected_records.
        Both commit before publishing, so a failed run still explains itself.
PUBLISH one transaction: upsert changed rows, soft-delete missing ones, sync categories, mark
        the run 'published'. A failing gate skips it, so the last good data stays live.

A re-run of the same snapshot writes nothing: unchanged rows are filtered out of the upsert
(last_seen_at is the snapshot's date, not now()), and categories are diffed, not replaced.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import duckdb
import psycopg
from psycopg import sql

from pipeline.config import ROOT, Settings

log = logging.getLogger(__name__)

SCHEMA_SQL = ROOT / "sql" / "schema.sql"
# Columns Postgres manages itself; Gold doesn't produce them (gold_products.sql header).
MANAGED_COLUMNS = frozenset(
    {"first_seen_at", "last_seen_at", "is_active", "updated_at", "search_vector"}
)
CATEGORY_COLUMNS = ("category", "aisle", "is_liquid", "display_order", "default_sort")
LOCK_KEY = 0x5041_434B  # 'PACK': one pipeline run at a time per database
BATCH_ROWS = 5_000
REJECT_RETENTION_RUNS = 14  # rejected_records keeps ~2 weeks of daily runs (free tier: 500 MB)

# Gate thresholds (DESIGN §9)
ROW_COUNT_DELTA_PCT = 20.0
INCOMPLETE_SHIFT_POINTS = 15.0
INCOMPLETE_SHIFT_MIN_PRODUCTS = 20  # smaller shelves swing 15 points on one product: noise
FRESHNESS_DAYS = 2
CAST_FAIL_PCT = 1.0


class LoadError(Exception):
    """The load can't proceed; the run ends with status 'error'."""


class RunInProgressError(LoadError):
    """Another pipeline run holds the lock."""


class SchemaDriftError(LoadError):
    """Gold's columns and products_staging's columns no longer line up."""


@dataclass(frozen=True)
class Snapshot:
    """Provenance of the Bronze snapshot the warehouse was built from (silver_source_snapshot)."""

    path: str
    snapshot_date: date
    sha256: str | None
    countries: tuple[str, ...]
    rows_scanned: int | None
    rows_in_scope: int | None

    @property
    def name(self) -> str:
        return Path(self.path).stem

    @property
    def seen_at(self) -> datetime:
        """first/last_seen_at value: deterministic, so replaying a snapshot changes nothing."""
        return datetime.combine(self.snapshot_date, time.min, UTC)


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # pass | warn | fail (dq_results.status)
    observed: float | None = None
    threshold: float | None = None
    detail: str | None = None


@dataclass(frozen=True)
class PublishStats:
    published: int
    inserted: int
    updated: int
    deactivated: int


@dataclass(frozen=True)
class LoadOutcome:
    status: str  # published | failed_audit
    checks: tuple[Check, ...]
    stats: PublishStats | None


# --------------------------------------------------------------------------- run bookkeeping


def apply_schema(conn: psycopg.Connection) -> None:
    """sql/schema.sql is idempotent (tested), so applying it every deploy is safe."""
    conn.execute(SCHEMA_SQL.read_text())


def acquire_lock(conn: psycopg.Connection) -> None:
    """Session-level advisory lock, held until the connection closes.

    Two overlapping runs would TRUNCATE each other's staging rows. Needs a direct or
    session-mode connection: a transaction pooler would drop the lock between statements.
    """
    if not conn.execute("select pg_try_advisory_lock(%s)", [LOCK_KEY]).fetchone()[0]:
        raise RunInProgressError("another PackCheck run holds the pipeline lock")


def start_run(
    conn: psycopg.Connection, run_id: str, countries: Sequence[str], git_sha: str | None
) -> None:
    with conn.transaction():
        # We hold the lock, so any run still 'running' died without cleaning up (killed runner).
        orphans = conn.execute(
            "update public.etl_runs set status = 'error', finished_at = clock_timestamp()"
            " where status = 'running'"
        ).rowcount
        if orphans:
            log.warning("marked %d orphaned 'running' run(s) as 'error'", orphans)
        conn.execute(
            "insert into public.etl_runs (run_id, started_at, status, countries, git_sha)"
            " values (%s, clock_timestamp(), 'running', %s, %s)",
            [run_id, list(countries), git_sha],
        )


def update_run(
    conn: psycopg.Connection, run_id: str, *, finish: bool = False, **fields: Any
) -> None:
    sets = [sql.SQL("{} = {}").format(sql.Identifier(k), sql.Placeholder(k)) for k in fields]
    if finish:
        sets += [
            sql.SQL("finished_at = clock_timestamp()"),
            sql.SQL("duration_s = round(extract(epoch from clock_timestamp() - started_at))"),
        ]
    conn.execute(
        sql.SQL("update public.etl_runs set {} where run_id = %(run_id)s").format(
            sql.SQL(", ").join(sets)
        ),
        {**fields, "run_id": run_id},
    )


def finish_run(conn: psycopg.Connection, run_id: str, status: str, **fields: Any) -> None:
    """One statement, so a crash can't leave a final status without its finished_at."""
    update_run(conn, run_id, finish=True, status=status, **fields)


# --------------------------------------------------------------------------- read the warehouse


def read_snapshot(wh: duckdb.DuckDBPyConnection) -> Snapshot:
    rel = wh.sql("select * from silver.silver_source_snapshot")
    row = dict(zip(rel.columns, rel.fetchall()[0], strict=True))
    if row["snapshot_date"] is None:
        raise LoadError(f"{row['bronze_path']} has no snapshot metadata; extract it with M2")
    return Snapshot(
        path=row["bronze_path"],
        snapshot_date=row["snapshot_date"],
        sha256=row["source_sha256"],
        countries=tuple(c for c in (row["countries"] or "").split(",") if c),
        rows_scanned=row["rows_scanned"],
        rows_in_scope=row["rows_in_scope"],
    )


def gold_columns(wh: duckdb.DuckDBPyConnection) -> list[str]:
    return [c for c in wh.sql("select * from gold.gold_products limit 0").columns]


def gold_select_list(wh: duckdb.DuckDBPyConnection) -> str:
    """Timestamps leave DuckDB as ISO text with an explicit +00 offset (the connection is UTC).

    Turning a DuckDB TIMESTAMPTZ into a Python datetime needs pytz (not a project dependency)
    and the session time zone; Postgres parses the text into timestamptz unambiguously.
    """
    rel = wh.sql("select * from gold.gold_products limit 0")
    return ", ".join(
        f'"{c}"::varchar' if str(t) == "TIMESTAMP WITH TIME ZONE" else f'"{c}"'
        for c, t in zip(rel.columns, rel.types, strict=True)
    )


def read_categories(wh: duckdb.DuckDBPyConnection) -> list[tuple]:
    cols = ", ".join(CATEGORY_COLUMNS)
    # M7c: a family (is_family) is an intermediate shelf that refine rules split; never published
    return wh.sql(
        f"select {cols} from ref.categories where not coalesce(is_family, false) order by display_order"
    ).fetchall()


def warehouse_counts(wh: duckdb.DuckDBPyConnection) -> dict[str, int]:
    return {
        "rows_rejected": wh.sql("select count(*) from silver.silver_rejects").fetchall()[0][0],
        "rows_incomplete": wh.sql(
            "select count(*) from gold.gold_products where is_incomplete"
        ).fetchall()[0][0],
    }


def _copy_rows(
    cur: psycopg.Cursor, statement: sql.Composable, rows: duckdb.DuckDBPyConnection
) -> None:
    """Stream DuckDB rows into a COPY in batches: memory stays flat whatever the row count."""
    with cur.copy(statement) as copy:
        while batch := rows.fetchmany(BATCH_ROWS):
            for row in batch:
                copy.write_row(row)


# --------------------------------------------------------------------------- WRITE


def check_columns(conn: psycopg.Connection, gold: Iterable[str]) -> None:
    """Gold must fill every staging column except the managed ones, and nothing else."""
    staging = {
        r[0]
        for r in conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'public' and table_name = 'products_staging'"
        ).fetchall()
    }
    gold = set(gold)
    missing, unfilled = gold - staging, staging - gold - MANAGED_COLUMNS
    if missing or unfilled:
        raise SchemaDriftError(
            f"Gold columns not in products_staging: {sorted(missing)}; "
            f"staging columns Gold doesn't fill: {sorted(unfilled)}"
        )


def stage(conn: psycopg.Connection, wh: duckdb.DuckDBPyConnection) -> int:
    cols = gold_columns(wh)
    check_columns(conn, cols)
    ident = sql.SQL(", ").join(map(sql.Identifier, cols))
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("truncate public.products_staging")
        rows = wh.execute(f"select {gold_select_list(wh)} from gold.gold_products order by code")
        _copy_rows(cur, sql.SQL("copy public.products_staging ({}) from stdin").format(ident), rows)
    return conn.execute("select count(*) from public.products_staging").fetchone()[0]


def record_rejects(conn: psycopg.Connection, wh: duckdb.DuckDBPyConnection, run_id: str) -> None:
    with conn.cursor() as cur:
        rows = wh.execute(
            "select ?::uuid, code, reason, payload::varchar from silver.silver_rejects"
            " order by reason, code, payload",
            [run_id],
        )
        _copy_rows(
            cur,
            sql.SQL("copy public.rejected_records (run_id, code, reason, payload) from stdin"),
            rows,
        )
        cur.execute(
            "delete from public.rejected_records where run_id not in"
            " (select run_id from public.etl_runs order by started_at desc limit %s)",
            [REJECT_RETENTION_RUNS],
        )


# --------------------------------------------------------------------------- AUDIT


def _one(conn: psycopg.Connection, query: str, params: Sequence[Any] = ()) -> Any:
    return conn.execute(query, params).fetchone()


def check_source_volume(snap: Snapshot, minimum: int) -> Check:
    n = snap.rows_in_scope or 0
    return Check(
        "source_volume",
        "fail" if n < minimum else "pass",
        n,
        minimum,
        f"{n} in-scope rows in {snap.name}",
    )


def check_row_count_delta(conn: psycopg.Connection, staged: int, accept: bool = False) -> Check:
    prev = _one(
        conn,
        "select rows_published from public.etl_runs where status = 'published'"
        " order by finished_at desc limit 1",
    )
    if not prev or not prev[0]:
        return Check(
            "row_count_delta", "pass", None, ROW_COUNT_DELTA_PCT, "first publish: no baseline"
        )
    pct = round(abs(staged - prev[0]) * 100.0 / prev[0], 2)
    status = ("warn" if accept else "fail") if pct > ROW_COUNT_DELTA_PCT else "pass"
    detail = f"{prev[0]} -> {staged} rows" + (" (accepted by operator)" if status == "warn" else "")
    return Check("row_count_delta", status, pct, ROW_COUNT_DELTA_PCT, detail)


def check_pk_unique_not_null(conn: psycopg.Connection) -> Check:
    nulls, dupes = _one(
        conn,
        "select count(*) filter (where code is null),"
        " count(code) - count(distinct code) from public.products_staging",
    )
    bad = nulls + dupes
    return Check(
        "pk_unique_not_null",
        "fail" if bad else "pass",
        bad,
        0,
        f"{nulls} null, {dupes} duplicate codes",
    )


def check_required_not_null(conn: psycopg.Connection) -> Check:
    """Every NOT NULL column of products, read from the catalog so it can't drift from schema.sql.

    Staging has no constraints, so without this a NULL name would crash the publish ('error')
    instead of failing the audit with a reason ('failed_audit').
    """
    cols = [
        r[0]
        for r in conn.execute(
            "select column_name from information_schema.columns where table_schema = 'public'"
            " and table_name = 'products' and is_nullable = 'NO' and column_name <> 'code'"
            " and column_name <> all(%s) order by ordinal_position",
            [sorted(MANAGED_COLUMNS)],
        ).fetchall()
    ]
    counts = sql.SQL(", ").join(
        sql.SQL("count(*) filter (where {} is null)").format(sql.Identifier(c)) for c in cols
    )
    row = conn.execute(sql.SQL("select {} from public.products_staging").format(counts)).fetchone()
    bad = {c: n for c, n in zip(cols, row, strict=True) if n}
    return Check(
        "required_not_null",
        "fail" if bad else "pass",
        sum(bad.values()),
        0,
        ", ".join(f"{c}: {n}" for c, n in bad.items()) or f"{len(cols)} columns",
    )


def _first_violation(conn: psycopg.Connection, table: str, fill: Any) -> str | None:
    """Insert into a constraint-only copy of `table` inside a rolled-back savepoint.

    Postgres itself judges the rows, so CHECKs added to schema.sql later are covered with no
    code change. Returns the first violation, or None.
    """
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(
                sql.SQL(
                    "create temp table probe (like public.{} including constraints including defaults)"
                ).format(sql.Identifier(table))
            )
            fill()
    except psycopg.errors.IntegrityError as e:
        return f"{table}: {e.diag.constraint_name or e.diag.column_name} ({e.sqlstate})"
    return None


def check_constraints(conn: psycopg.Connection, categories: Sequence[tuple]) -> Check:
    """Every CHECK / NOT NULL the publish would hit, tested before publishing.

    Staging has no constraints, so without this a nova_group of 7 would pass every gate and
    then crash the publish ('error') instead of failing the audit with a reason.
    """
    cols = sql.SQL(", ").join(
        sql.Identifier(r[0])
        for r in conn.execute(
            "select column_name from information_schema.columns where table_schema = 'public'"
            " and table_name = 'products_staging' and column_name <> all(%s)",
            [sorted(MANAGED_COLUMNS)],
        ).fetchall()
    )
    insert_products = sql.SQL("insert into probe ({0}) select {0} from public.products_staging")
    problems = [
        _first_violation(conn, "products", lambda: conn.execute(insert_products.format(cols))),
        _first_violation(
            conn,
            "categories",
            lambda: conn.cursor().executemany(
                f"insert into probe ({', '.join(CATEGORY_COLUMNS)}) values (%s, %s, %s, %s, %s)",
                categories,
            ),
        ),
    ]
    orders = [c[3] for c in categories]
    if len(set(orders)) != len(orders):  # a UNIQUE index: LIKE ... INCLUDING CONSTRAINTS skips it
        problems.append("categories: duplicate display_order in the seed")
    problems = [p for p in problems if p]
    return Check(
        "constraints_ok",
        "fail" if problems else "pass",
        len(problems),
        0,
        "; ".join(problems) or "products + categories pass every CHECK",
    )


def check_taxonomy_coverage(conn: psycopg.Connection) -> Check:
    n = _one(
        conn,
        "select count(*) from public.products_staging where aisle is null or category is null",
    )[0]
    return Check(
        "taxonomy_coverage", "fail" if n else "pass", n, 0, "rows missing aisle or category"
    )


def check_category_known(conn: psycopg.Connection, categories: Sequence[tuple]) -> Check:
    known = [c[0] for c in categories]
    unknown = [
        r[0]
        for r in conn.execute(
            "select distinct category from public.products_staging"
            " where category <> all(%s) order by 1",
            [known],
        ).fetchall()
    ]
    return Check(
        "category_known",
        "fail" if unknown else "pass",
        len(unknown),
        0,
        ", ".join(unknown) or f"{len(known)} shelves",
    )


def check_incomplete_rate_shift(conn: psycopg.Connection) -> Check:
    """Per shelf: % incomplete in staging vs. what's live now (= the last published run)."""
    row = _one(
        conn,
        """
        with new as (select category, count(*) as n, avg(is_incomplete::int) * 100 as pct
                     from public.products_staging group by category),
             old as (select category, count(*) as n, avg(is_incomplete::int) * 100 as pct
                     from public.products where is_active group by category)
        select new.category, round(new.pct - old.pct, 2)
        from new join old using (category)
        where new.n >= %(min)s and old.n >= %(min)s
        order by new.pct - old.pct desc, new.category limit 1
        """,
        {"min": INCOMPLETE_SHIFT_MIN_PRODUCTS},
    )
    if row is None:
        return Check("incomplete_rate_shift", "pass", None, INCOMPLETE_SHIFT_POINTS, "no baseline")
    shelf, shift = row[0], float(row[1])
    status = "warn" if shift > INCOMPLETE_SHIFT_POINTS else "pass"
    return Check(
        "incomplete_rate_shift",
        status,
        shift,
        INCOMPLETE_SHIFT_POINTS,
        f"largest rise: {shelf} {shift:+.2f} points",
    )


def check_source_freshness(snap: Snapshot, today: date) -> Check:
    age = (today - snap.snapshot_date).days
    status = "warn" if age > FRESHNESS_DAYS else "pass"
    return Check("source_freshness", status, age, FRESHNESS_DAYS, f"snapshot {snap.snapshot_date}")


def check_numeric_cast_failures(wh: duckdb.DuckDBPyConnection) -> Check:
    rows = wh.sql(
        "select source_column, non_empty_cells, failed_casts, example"
        " from silver.silver_cast_failures where failed_casts > 0 order by source_column"
    ).fetchall()
    worst = max((100.0 * f / n for _, n, f, _ in rows), default=0.0)
    status = "fail" if worst > CAST_FAIL_PCT else "warn" if rows else "pass"
    detail = "; ".join(f"{c}: {f}/{n} (e.g. {e!r})" for c, n, f, e in rows) or "0 failures"
    return Check("numeric_cast_failures", status, round(worst, 4), CAST_FAIL_PCT, detail)


def check_snapshot_not_older(conn: psycopg.Connection, snap: Snapshot, allow_older: bool) -> Check:
    """Replaying an older snapshot over newer live data is a rollback: allowed only on purpose."""
    live = _one(conn, "select max(last_seen_at) from public.products")[0]
    live_day = live and live.astimezone(UTC).date()  # seen_at is midnight UTC: compare in UTC
    if live is None or snap.seen_at >= live:
        return Check("snapshot_not_older", "pass", None, None, f"live: {live_day}")
    status = "warn" if allow_older else "fail"
    return Check(
        "snapshot_not_older",
        status,
        None,
        None,
        f"{snap.snapshot_date} is older than live {live_day}"
        + (" (rollback allowed)" if allow_older else "; pass --allow-older to roll back"),
    )


def audit(
    conn: psycopg.Connection,
    wh: duckdb.DuckDBPyConnection,
    snap: Snapshot,
    settings: Settings,
    *,
    staged: int,
    today: date,
    allow_older: bool,
    accept_row_delta: bool = False,
) -> list[Check]:
    categories = read_categories(wh)
    return [
        check_source_volume(snap, settings.min_source_rows),
        check_row_count_delta(conn, staged, accept_row_delta),
        check_pk_unique_not_null(conn),
        check_required_not_null(conn),
        check_taxonomy_coverage(conn),
        check_category_known(conn, categories),
        check_constraints(conn, categories),
        check_incomplete_rate_shift(conn),
        check_source_freshness(snap, today),
        check_numeric_cast_failures(wh),
        check_snapshot_not_older(conn, snap, allow_older),
    ]


def record_checks(conn: psycopg.Connection, run_id: str, checks: Iterable[Check]) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "insert into public.dq_results (run_id, check_name, status, observed, threshold, detail)"
            " values (%s, %s, %s, %s, %s, %s)",
            [(run_id, c.name, c.status, c.observed, c.threshold, c.detail) for c in checks],
        )


# --------------------------------------------------------------------------- PUBLISH

_DIFF = """
select count(*) filter (where p.code is null),
       count(*) filter (where p.code is not null
                        and (p.row_hash is distinct from s.row_hash or not p.is_active))
from public.products_staging s left join public.products p using (code)
"""

# Rows whose content (row_hash), activity and last_seen_at are all unchanged are filtered out
# by the WHERE: Postgres would otherwise write a new row version (and index entries) for each,
# even with identical values. That filter is what makes a same-snapshot re-run write nothing.
_UPSERT = """
insert into public.products as p ({cols}, first_seen_at, last_seen_at, is_active, updated_at)
select {cols}, %(seen)s, %(seen)s, true, now() from public.products_staging
on conflict (code) do update set
    {assign},
    last_seen_at = greatest(p.last_seen_at, excluded.last_seen_at),
    is_active = true,
    updated_at = case when p.row_hash is distinct from excluded.row_hash or not p.is_active
                      then now() else p.updated_at end
where p.row_hash is distinct from excluded.row_hash
   or not p.is_active
   or p.last_seen_at < excluded.last_seen_at
"""

_DEACTIVATE = """
update public.products p set is_active = false, updated_at = now()
where p.is_active
  and not exists (select 1 from public.products_staging s where s.code = p.code)
"""


def publish_products(
    conn: psycopg.Connection, cols: Sequence[str], seen_at: datetime
) -> tuple[int, int, int]:
    inserted, updated = _one(conn, _DIFF)
    assign = sql.SQL(", ").join(
        sql.SQL("{0} = excluded.{0}").format(sql.Identifier(c)) for c in cols if c != "code"
    )
    upsert = sql.SQL(_UPSERT).format(
        cols=sql.SQL(", ").join(map(sql.Identifier, cols)), assign=assign
    )
    conn.execute(upsert, {"seen": seen_at})
    deactivated = conn.execute(_DEACTIVATE).rowcount
    return inserted, updated, deactivated


def publish_categories(conn: psycopg.Connection, categories: Sequence[tuple]) -> None:
    """Diff the shelf table against the seed: a retired shelf disappears, unchanged rows aren't touched.

    display_order is UNIQUE DEFERRABLE INITIALLY DEFERRED, so two shelves can swap order here.
    """
    conn.execute(
        "delete from public.categories where category <> all(%s)", [[c[0] for c in categories]]
    )
    with conn.cursor() as cur:
        cur.executemany(
            """
            insert into public.categories as c (category, aisle, is_liquid, display_order, default_sort)
            values (%s, %s, %s, %s, %s)
            on conflict (category) do update set
                aisle = excluded.aisle, is_liquid = excluded.is_liquid,
                display_order = excluded.display_order, default_sort = excluded.default_sort
            where (c.aisle, c.is_liquid, c.display_order, c.default_sort)
                  is distinct from (excluded.aisle, excluded.is_liquid,
                                    excluded.display_order, excluded.default_sort)
            """,
            categories,
        )


def publish(
    conn: psycopg.Connection,
    run_id: str,
    wh: duckdb.DuckDBPyConnection,
    snap: Snapshot,
    staged: int,
) -> PublishStats:
    """One transaction: users see the old snapshot or the new one, never a mix."""
    with conn.transaction():
        inserted, updated, deactivated = publish_products(conn, gold_columns(wh), snap.seen_at)
        publish_categories(conn, read_categories(wh))
        stats = PublishStats(staged, inserted, updated, deactivated)
        finish_run(
            conn,
            run_id,
            "published",
            rows_published=staged,
            rows_inserted=inserted,
            rows_updated=updated,
            rows_deactivated=deactivated,
        )
    return stats


# --------------------------------------------------------------------------- entry point


def load_warehouse(
    conn: psycopg.Connection,
    run_id: str,
    warehouse: Path,
    settings: Settings,
    *,
    allow_older: bool = False,
    accept_row_delta: bool = False,
    today: date | None = None,
    extra_checks: Sequence[Check] = (),
) -> LoadOutcome:
    """Write -> Audit -> Publish one built warehouse. The caller owns the lock and the run row."""
    today = today or datetime.now(UTC).date()
    config = {"memory_limit": settings.duckdb_memory_limit, "TimeZone": "UTC"}
    with duckdb.connect(str(warehouse), read_only=True, config=config) as wh:
        snap = read_snapshot(wh)
        provenance = {
            "source_snapshot": snap.name,
            "source_sha256": snap.sha256,
            "rows_scanned": snap.rows_scanned,
            "rows_in_scope": snap.rows_in_scope,
        }
        if snap.countries:
            provenance["countries"] = list(snap.countries)
        update_run(conn, run_id, **provenance, **warehouse_counts(wh))
        staged = stage(conn, wh)
        gates = audit(
            conn,
            wh,
            snap,
            settings,
            staged=staged,
            today=today,
            allow_older=allow_older,
            accept_row_delta=accept_row_delta,
        )
        checks = (*extra_checks, *gates)
        with conn.transaction():
            record_checks(conn, run_id, checks)
            record_rejects(conn, wh, run_id)
        for c in checks:
            log.log(
                logging.WARNING if c.status != "pass" else logging.INFO,
                "gate %-22s %-4s observed=%s %s",
                c.name,
                c.status,
                c.observed,
                c.detail or "",
            )
        if any(c.status == "fail" for c in checks):
            finish_run(conn, run_id, "failed_audit")
            return LoadOutcome("failed_audit", checks, None)
        return LoadOutcome("published", checks, publish(conn, run_id, wh, snap, staged))
