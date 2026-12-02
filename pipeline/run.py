"""One pipeline run: extract -> dbt build -> Write-Audit-Publish, recorded in etl_runs.

    uv run python -m pipeline.run                                   # daily: data/raw -> live
    uv run python -m pipeline.run --snapshot data/bronze/<file>     # backfill: skip extract

The etl_runs row opens before the first stage, so a failure anywhere (download, extract, dbt,
load) leaves a row: 'published', 'failed_audit' (a gate or dbt data test said no) or 'error'.
Env: PACKCHECK_DB_URL, a direct or session-mode Postgres URL (a secret: never logged).
Exit code: 0 published, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
import uuid
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

import psycopg

from pipeline import load
from pipeline.config import ROOT, Settings, load_settings
from pipeline.extract import extract, peak_rss_mib

log = logging.getLogger(__name__)
DBT = ROOT / "scripts" / "dbt.sh"


class DbtBuildError(load.LoadError):
    """dbt could not build (compile error, model error, test SQL error): not a data verdict."""


def git_sha() -> str | None:
    if sha := os.environ.get("GITHUB_SHA"):
        return sha
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def dbt_check(results: dict[str, Any]) -> load.Check:
    """Turn dbt's run_results.json into one dq_results row.

    A failing data test (e.g. the golden-set precision gate) is a data verdict: 'fail', so the
    run ends 'failed_audit'. An erroring or skipped node means Gold may be stale or partial,
    which is a broken build, not a verdict: raise, so the run ends 'error'.
    """
    nodes = results["results"]
    tests = [r for r in nodes if r["unique_id"].startswith("test.")]
    failed = sorted(r["unique_id"].split(".")[2] for r in tests if r["status"] == "fail")
    broken = sorted(r["unique_id"] for r in nodes if r["status"] in ("error", "runtime error"))
    skipped = [r for r in nodes if r["status"] == "skipped"]
    if broken or (skipped and not failed):
        raise DbtBuildError(f"dbt build broke: {broken or [r['unique_id'] for r in skipped][:5]}")
    if not tests:  # a build that ran no data tests proves nothing: never a silent 'pass'
        raise DbtBuildError("dbt build ran no data tests")
    warned = sorted(r["unique_id"].split(".")[2] for r in tests if r["status"] == "warn")
    status = "fail" if failed else "warn" if warned else "pass"
    detail = ", ".join(failed or warned) or f"{len(tests)} data tests passed"
    return load.Check("dbt_tests", status, len(failed or warned), 0, detail)


def dbt_build(bronze: Path, warehouse: Path) -> load.Check:
    """Build Silver/Gold from one Bronze snapshot; the result decides whether loading may start."""
    env = {
        **{k: v for k, v in os.environ.items() if k != "PACKCHECK_DB_URL"},  # dbt never needs it
        "PACKCHECK_BRONZE_PATH": str(bronze),
        "PACKCHECK_DUCKDB_PATH": str(warehouse),
    }
    with tempfile.TemporaryDirectory() as target:  # fresh dir: never read a stale run_results.json
        proc = subprocess.run(
            [str(DBT), "build", "--target-path", target],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        results = Path(target) / "run_results.json"
        if not results.exists():
            raise DbtBuildError(
                f"dbt wrote no results (exit {proc.returncode}):\n{proc.stdout[-3000:]}"
            )
        check = dbt_check(json.loads(results.read_text()))
    if check.status != "pass":
        log.warning("dbt output:\n%s", proc.stdout[-3000:])
    return check


def _stages(
    conn: psycopg.Connection,
    run_id: str,
    settings: Settings,
    *,
    source: Path | None,
    snapshot: Path | None,
    force: bool,
    today: date | None,
    **gate_options: bool,
) -> load.LoadOutcome:
    if snapshot is None:
        snapshot = extract(settings, source, force=force).snapshot
    elif not snapshot.exists():
        raise FileNotFoundError(snapshot)
    load.update_run(conn, run_id, source_snapshot=snapshot.stem)
    check = dbt_build(snapshot.resolve(), settings.warehouse)
    if check.status == "fail":  # Gold failed its own tests: never stage it
        load.record_checks(conn, run_id, [check])
        load.finish_run(conn, run_id, "failed_audit")
        return load.LoadOutcome("failed_audit", (check,), None)
    return load.load_warehouse(
        conn,
        run_id,
        settings.warehouse,
        settings,
        today=today,
        extra_checks=[check],
        **gate_options,
    )


def run(
    settings: Settings,
    db_url: str,
    *,
    source: Path | None = None,
    snapshot: Path | None = None,
    force: bool = False,
    allow_older: bool = False,
    accept_row_delta: bool = False,
    init_schema: bool = False,
    today: date | None = None,
) -> tuple[str, load.LoadOutcome]:
    """Returns (run_id, outcome). Any exception marks the run 'error' and is re-raised."""
    run_id = str(uuid.uuid4())
    with psycopg.connect(db_url, autocommit=True) as conn:
        load.acquire_lock(conn)  # before any DDL: two runs must never alter tables at once
        if init_schema:
            load.apply_schema(conn)
        load.start_run(conn, run_id, settings.countries, git_sha())
        try:
            outcome = _stages(
                conn,
                run_id,
                settings,
                source=source,
                snapshot=snapshot,
                force=force,
                today=today,
                allow_older=allow_older,
                accept_row_delta=accept_row_delta,
            )
        except BaseException:  # incl. KeyboardInterrupt: never leave a run 'running'
            try:
                load.finish_run(conn, run_id, "error")
            except Exception:
                log.exception("could not mark run %s as 'error'", run_id)
            raise
    return run_id, outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, help="OFF CSV export (default: settings.raw_csv)")
    parser.add_argument(
        "--snapshot", type=Path, help="backfill: load this Bronze file, skip extract"
    )
    parser.add_argument(
        "--force", action="store_true", help="extract: replace a same-date snapshot"
    )
    parser.add_argument(
        "--allow-older", action="store_true", help="publish a snapshot older than live (rollback)"
    )
    parser.add_argument(
        "--accept-row-delta",
        action="store_true",
        help="OFF really dropped/added >20%% of rows: record row_count_delta as warn, not fail",
    )
    parser.add_argument("--init-schema", action="store_true", help="apply sql/schema.sql first")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    db_url = os.environ.get("PACKCHECK_DB_URL")
    if not db_url:
        parser.error("PACKCHECK_DB_URL is not set")
    run_id, outcome = run(
        load_settings(),
        db_url,
        source=args.source,
        snapshot=args.snapshot,
        force=args.force,
        allow_older=args.allow_older,
        accept_row_delta=args.accept_row_delta,
        init_schema=args.init_schema,
    )
    print(
        json.dumps(
            {
                "run_id": run_id,
                "status": outcome.status,
                "stats": outcome.stats and asdict(outcome.stats),
                "checks": {c.name: c.status for c in outcome.checks},
                "peak_rss_mib": peak_rss_mib(),
            }
        )
    )
    return 0 if outcome.status == "published" else 1


if __name__ == "__main__":
    sys.exit(main())
