"""M5: the etl.yml contract, and scripts/bronze_release.sh against a fake `gh`."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import duckdb
import pytest
import yaml  # PyYAML ships with dbt-core

from pipeline import run
from scripts.same_bronze import SAME_KEYS
from tests.conftest import ROOT

WORKFLOW = yaml.safe_load((ROOT / ".github" / "workflows" / "etl.yml").read_text())
TRIGGERS = WORKFLOW[True]  # YAML 1.1 reads the bare key `on` as boolean True
STEPS = WORKFLOW["jobs"]["etl"]["steps"]
DEPLOY = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"][
    "deploy-pipeline"
]
SCRIPT = ROOT / "scripts" / "bronze_release.sh"


def step(name: str) -> dict:
    return next(s for s in STEPS if s.get("name") == name)


def test_runs_daily_after_off_regenerates_the_export() -> None:
    (cron,) = (s["cron"] for s in TRIGGERS["schedule"])
    _minute, hour, *rest = cron.split()
    assert hour == "12" and rest == ["*", "*", "*"]  # daily, after OFF's ~10:00 UTC export


def test_manual_inputs_cover_backfill_and_overrides() -> None:
    assert set(TRIGGERS["workflow_dispatch"]["inputs"]) == {
        "snapshot",
        "allow_older",
        "accept_row_delta",
        "force",
    }


def test_runs_never_overlap_or_get_cancelled_mid_publish() -> None:
    assert WORKFLOW["concurrency"] == {"group": "etl", "cancel-in-progress": False}
    assert WORKFLOW["jobs"]["etl"]["timeout-minutes"] <= 60


def test_no_expression_is_spliced_into_shell() -> None:
    """Inputs and secrets reach `run:` only via env vars: no script injection."""
    for s in STEPS:
        assert "${{" not in s.get("run", ""), s.get("name")


def test_the_db_secret_is_given_to_one_step_only() -> None:
    holders = [s["name"] for s in STEPS if "secrets." in str(s.get("env", {}))]
    assert holders == ["Run pipeline"]
    assert "secrets." not in str(WORKFLOW["jobs"]["etl"].get("env", {}))


def test_bronze_is_archived_even_after_a_failed_run() -> None:
    assert step("Archive Bronze snapshot")["if"] == "always() && !inputs.snapshot"


def test_backfill_and_daily_steps_are_mutually_exclusive() -> None:
    assert step("Fetch backfill snapshot")["if"] == "inputs.snapshot"
    assert step("Prefetch recent Bronze snapshots")["if"] == "${{ !inputs.snapshot }}"
    names = [s.get("name") for s in STEPS]
    assert names.index("Prefetch recent Bronze snapshots") < names.index("Run pipeline")


def test_checkout_has_the_history_the_skip_check_needs() -> None:
    """pipeline.run diffs HEAD against the last published commit: a shallow clone can't."""
    for steps in (STEPS, DEPLOY["steps"]):
        (checkout,) = (s for s in steps if s.get("uses", "").startswith("actions/checkout"))
        assert checkout["with"]["fetch-depth"] == 0


def test_merged_pipeline_code_starts_a_run_only_after_green_ci() -> None:
    assert set(DEPLOY["needs"]) == {"checks", "web"}
    assert DEPLOY["if"] == "github.event_name == 'push'"  # never from a pull request
    assert DEPLOY["permissions"] == {"contents": "read", "actions": "write"}
    script = DEPLOY["steps"][-1]["run"]
    assert "gh workflow run etl.yml --ref main" in script and "${{" not in script
    (diff,) = (line for line in script.splitlines() if "git diff --quiet" in line)
    paths = diff.split(" -- ")[1].removesuffix("; then").split()
    assert tuple(paths) == run.PIPELINE_PATHS


def test_every_action_is_pinned_to_a_commit() -> None:
    """A tag can be moved to other code; a commit can't. etl.yml's token may write releases."""
    uses = [
        line.split("uses:")[1].strip()
        for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        for line in workflow.read_text().splitlines()
        if re.match(r"\s*(- )?uses:", line)
    ]
    assert len(uses) >= 6
    for use in uses:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", use), use


# --------------------------------------------------------------------------- bronze_release.sh

FAKE_GH = r"""#!/usr/bin/env bash
# Minimal `gh release` stand-in: releases are directories under $FAKE_GH_STATE.
echo "$*" >> "$FAKE_GH_STATE/calls.log"
[[ "$1" == release ]] || exit 1
cmd="$2"; tag="$3"; dir="$FAKE_GH_STATE/$tag"
case "$cmd" in
  view)
    [[ -d "$dir" ]] || exit 1
    if [[ "${4:-}" == --json ]]; then ls "$dir"; fi ;;
  create) mkdir -p "$dir" ;;
  upload) cp "$4" "$dir/" ;;
  download)
    pattern="$5"; out="$7"; found=1
    for f in "$dir"/$pattern; do [[ -f "$f" ]] && cp "$f" "$out/" && found=0; done
    exit $found ;;
esac
"""


@pytest.fixture
def gh(tmp_path: Path) -> dict[str, str]:
    bin_dir, state = tmp_path / "bin", tmp_path / "releases"
    bin_dir.mkdir()
    state.mkdir()
    fake = bin_dir / "gh"
    fake.write_text(FAKE_GH)
    fake.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_GH_STATE": str(state),
        "PACKCHECK_DATA_DIR": str(tmp_path / "data"),
    }


def sh(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args], env=env, capture_output=True, text=True, check=False
    )


def calls(env: dict[str, str]) -> list[str]:
    return Path(env["FAKE_GH_STATE"], "calls.log").read_text().splitlines()


def test_upload_archives_once_into_a_monthly_release(gh: dict[str, str]) -> None:
    bronze = Path(gh["PACKCHECK_DATA_DIR"], "bronze")
    bronze.mkdir(parents=True)
    (bronze / "india_raw_2026-11-29.parquet").write_bytes(b"day 1")
    first = sh(gh, "upload")
    assert first.returncode == 0 and "archived: bronze-2026-11/" in first.stdout
    second = sh(gh, "upload")  # e.g. a re-run of the same day
    assert "already archived" in second.stdout
    assert sum(c.startswith("release upload") for c in calls(gh)) == 1  # never overwritten
    assert sum(c.startswith("release create") for c in calls(gh)) == 1


def test_upload_with_nothing_to_archive_succeeds(gh: dict[str, str]) -> None:
    out = sh(gh, "upload")  # skipped_unchanged days produce no snapshot
    assert out.returncode == 0 and "no Bronze snapshot" in out.stdout


def test_download_fetches_the_named_snapshot(gh: dict[str, str]) -> None:
    release = Path(gh["FAKE_GH_STATE"], "bronze-2026-11")
    release.mkdir()
    (release / "india_raw_2026-11-29.parquet").write_bytes(b"day 1")
    out = sh(gh, "download", "india_raw_2026-11-29.parquet")
    assert out.returncode == 0
    assert Path(out.stdout.strip()).read_bytes() == b"day 1"


@pytest.mark.parametrize("name", ["../../etc/passwd", "india_raw_2026-11-29.csv", "x; rm -rf ~"])
def test_download_rejects_names_that_are_not_snapshots(gh: dict[str, str], name: str) -> None:
    out = sh(gh, "download", name)
    assert out.returncode != 0 and re.search("not a Bronze snapshot name", out.stderr)


def test_upload_refuses_a_different_file_under_an_archived_name(gh: dict[str, str]) -> None:
    """Backfills replay the Release copy, so it must be the file the live data came from."""
    release = Path(gh["FAKE_GH_STATE"], "bronze-2026-11")
    release.mkdir()
    (release / "india_raw_2026-11-29.parquet").write_bytes(b"dump A")
    bronze = Path(gh["PACKCHECK_DATA_DIR"], "bronze")
    bronze.mkdir(parents=True)
    (bronze / "india_raw_2026-11-29.parquet").write_bytes(b"dump B")
    out = sh(gh, "upload")
    assert out.returncode != 0 and "DIFFERENT contents" in out.stderr
    assert (release / "india_raw_2026-11-29.parquet").read_bytes() == b"dump A"


def write_snapshot(
    path: Path, rows: str, compression: str, second: str = "name", **provenance: str | None
) -> None:
    """A small Parquet file with Bronze's provenance keys (None leaves a key out)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = dict.fromkeys(SAME_KEYS, "1") | provenance
    kv = ", ".join(f"{k}: '{v}'" for k, v in meta.items() if v is not None)
    with duckdb.connect() as con:
        con.execute(
            f"COPY (SELECT * FROM (VALUES {rows}) AS t(code, {second})) TO '{path}' "
            f"(FORMAT parquet, COMPRESSION {compression}, KV_METADATA {{{kv}}})"
        )


ROWS = "('1', 'Milk'), ('1', 'Milk'), ('2', NULL)"


@pytest.mark.parametrize(
    ("rows", "provenance", "same"),
    [
        pytest.param(ROWS, {}, True, id="same rows in other bytes"),
        pytest.param(ROWS, {"rows_bad_modified_t": "9"}, True, id="clock-dependent count"),
        pytest.param(ROWS.replace("NULL", "''"), {}, False, id="NULL became empty"),
        pytest.param("('1', 'Milk'), ('2', NULL)", {}, False, id="a duplicate row is gone"),
        pytest.param(ROWS + ", ('3', 'Ghee')", {}, False, id="a row was added"),
        pytest.param(ROWS, {"source_sha256": "2"}, False, id="another dump"),
        pytest.param(ROWS, {"second": "brand"}, False, id="a column was renamed"),
    ],
)
def test_upload_compares_what_a_snapshot_holds_not_its_bytes(
    gh: dict[str, str], rows: str, provenance: dict[str, str], same: bool
) -> None:
    """Another DuckDB version writes the same rows in other bytes (here: other compression)."""
    name = "india_raw_2026-11-29.parquet"
    archived = Path(gh["FAKE_GH_STATE"], "bronze-2026-11", name)
    local = Path(gh["PACKCHECK_DATA_DIR"], "bronze", name)
    write_snapshot(archived, ROWS, "zstd")
    write_snapshot(local, rows, "snappy", **provenance)
    before = archived.read_bytes()
    assert before != local.read_bytes()
    out = sh(gh, "upload")
    assert (out.returncode == 0) is same, out.stderr
    assert ("archived copy kept" in out.stdout) is same
    assert ("DIFFERENT contents" in out.stderr) is not same
    assert archived.read_bytes() == before  # never overwritten either way


def test_upload_refuses_when_neither_file_says_which_dump_it_came_from(gh: dict[str, str]) -> None:
    """Two missing sha256 values are equal, but they prove nothing."""
    name = "india_raw_2026-11-29.parquet"
    archived = Path(gh["FAKE_GH_STATE"], "bronze-2026-11", name)
    write_snapshot(archived, ROWS, "zstd", source_sha256=None)
    local = Path(gh["PACKCHECK_DATA_DIR"], "bronze", name)
    write_snapshot(local, ROWS, "snappy", source_sha256=None)
    out = sh(gh, "upload")
    assert out.returncode != 0 and "source_sha256" in out.stderr


def test_prefetch_restores_only_recent_snapshots(gh: dict[str, str]) -> None:
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC).date()
    recent, old = today - timedelta(days=1), today - timedelta(days=40)
    for d in (recent, old):
        release = Path(gh["FAKE_GH_STATE"], f"bronze-{d:%Y-%m}")
        release.mkdir(exist_ok=True)
        (release / f"india_raw_{d}.parquet").write_bytes(b"x")
    assert sh(gh, "prefetch", "3").returncode == 0
    got = sorted(p.name for p in Path(gh["PACKCHECK_DATA_DIR"], "bronze").iterdir())
    assert got == [f"india_raw_{recent}.parquet"]
