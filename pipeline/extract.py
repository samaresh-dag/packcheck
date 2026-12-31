"""M2 Extract: OFF CSV export -> in-scope, column-projected, dated Bronze Parquet.

Bronze is "as received": original OFF column names, every value raw text (Silver does the
TRY_CAST and counts failures, DESIGN §9). Only two things happen here: keep the 26 columns
we use, and keep the rows whose countries_tags contain a configured country.

Guarantees (QUALITY_BAR M2, G3, G4, G6):
  - Deterministic: the snapshot date comes from the data (newest plausible last_modified_t),
    rows are fully ordered, so the same dump always produces the same file, byte for byte
    (with the same DuckDB version: another one may write the same rows in other bytes).
  - Idempotent: re-running the same dump rewrites the same name (temp file + atomic rename).
    A DIFFERENT dump with the same date is refused unless forced: snapshots are immutable.
  - Bounded: DuckDB streams the gzip under memory_limit (M2 full run: 716 MiB peak).
  - Honest: a truncated/corrupt gzip fails; every malformed line is counted with a reason
    (never silently padded or dropped); a missing source column fails fast.

Run: uv run python -m pipeline.extract [--source PATH] [--force]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import os
import resource
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import duckdb

from pipeline.config import Settings, load_settings

log = logging.getLogger("packcheck.extract")

# The only OFF columns Silver/Gold need (DESIGN §6). Names kept exactly as OFF ships them.
BRONZE_COLUMNS: tuple[str, ...] = (
    "code",
    "product_name",
    "generic_name",
    "brands",
    "categories_tags",
    "countries_tags",
    "ingredients_text",
    "ingredients_analysis_tags",
    "additives_n",
    "nova_group",
    "serving_size",
    "serving_quantity",
    "image_url",
    "last_modified_t",
    "energy-kcal_100g",
    "energy-kj_100g",
    "energy_100g",
    "proteins_100g",
    "carbohydrates_100g",
    "fat_100g",
    "fiber_100g",
    "sugars_100g",
    "sodium_100g",
    "salt_100g",
    "saturated-fat_100g",
    "trans-fat_100g",
)
BRONZE_SCHEMA_VERSION = "1"
# DuckDB logs one reject row per bad FIELD (a short line yields up to ~210), and stops
# logging at this cap (per scan). 50k rows records >= ~240 bad lines exactly, in bounded
# memory. Above the cap the count would be a silent undercount, so the extract fails instead
# (M0 found 0 malformed lines in 4.9M: hundreds means the export format broke).
REJECTS_LIMIT = 50_000
REJECTS = "source_rejects"
# A last_modified_t further ahead than this is a bad value, not an edit (it would otherwise
# name the snapshot, e.g. 'india_raw_2100-01-01'). Such rows are kept but don't date the dump.
FUTURE_TOLERANCE_S = 86_400


class SourceSchemaError(RuntimeError):
    """The OFF export no longer has the columns Bronze promises downstream."""


class SourceFormatError(RuntimeError):
    """Too many malformed lines to count exactly: the export format itself changed."""


class SourceIntegrityError(RuntimeError):
    """The file itself is broken (e.g. a truncated download), so its rows can't be trusted."""


class SnapshotConflictError(RuntimeError):
    """A different dump already owns this snapshot name; Bronze snapshots are immutable."""


@dataclass(frozen=True)
class ExtractResult:
    snapshot: Path
    snapshot_date: str
    countries: tuple[str, ...]
    source_sha256: str
    rows_scanned: int
    rows_malformed: int
    rows_bad_modified_t: int
    rows_in_scope: int
    seconds: float


def _lit(value: str) -> str:
    """SQL string literal (paths, column names and settings can't be bound as parameters)."""
    return "'" + value.replace("'", "''") + "'"


def read_header(source: Path) -> list[str]:
    opener = gzip.open if source.suffix == ".gz" else open
    with opener(source, "rb") as fh:
        return fh.readline().decode("utf-8").rstrip("\r\n").split("\t")


def check_schema(header: list[str]) -> None:
    """Schema contract at the boundary: fail loudly on drift, never load silent NULLs."""
    missing = [c for c in BRONZE_COLUMNS if c not in header]
    dupes = sorted({c for c in header if header.count(c) > 1})
    if missing or dupes:
        raise SourceSchemaError(f"OFF export changed: missing={missing} duplicated={dupes}")


def source_relation(source: Path, header: list[str]) -> str:
    """read_csv over the export with an explicit all-text schema taken from its own header.

    auto_detect=false: no sniffing, so the parse can't change with the sample DuckDB happens
    to look at. store_rejects: bad lines go to the rejects table with a reason instead of
    being NULL-padded into shifted columns.
    """
    columns = "{" + ", ".join(f"{_lit(c)}: 'VARCHAR'" for c in header) + "}"
    return (
        f"read_csv({_lit(str(source))}, delim = '\\t', quote = '', escape = '', header = true, "
        f"auto_detect = false, columns = {columns}, "
        f"store_rejects = true, rejects_table = {_lit(REJECTS)}, "
        f"rejects_scan = {_lit(REJECTS + '_scans')}, rejects_limit = {REJECTS_LIMIT})"
    )


class _HashingReader:
    """File wrapper that hashes every byte read through it."""

    def __init__(self, raw: BinaryIO, digest: hashlib._Hash) -> None:
        self.raw, self.digest = raw, digest

    def read(self, n: int = -1) -> bytes:
        data = self.raw.read(n)
        self.digest.update(data)
        return data


def verify_and_hash(source: Path) -> str:
    """sha256 of the file. A .gz is also decompressed to its end: DuckDB 1 reads a truncated
    gzip without error (half a dump would pass as a smaller one), Python's gzip raises."""
    digest = hashlib.sha256()
    with source.open("rb") as raw:
        if source.suffix != ".gz":
            for chunk in iter(lambda: raw.read(8 << 20), b""):
                digest.update(chunk)
            return digest.hexdigest()
        try:
            with gzip.GzipFile(fileobj=_HashingReader(raw, digest)) as gz:  # type: ignore[arg-type]
                while gz.read(8 << 20):
                    pass
        except (EOFError, OSError, zlib.error) as exc:
            raise SourceIntegrityError(f"{source.name} is truncated or corrupt: {exc}") from exc
    return digest.hexdigest()


def scope_slug(countries: tuple[str, ...]) -> str:
    """('en:united-states', 'en:india') -> 'india+united-states' (sorted: order-independent)."""
    return "+".join(sorted(c.removeprefix("en:") for c in countries))


def scan_source(con: duckdb.DuckDBPyConnection, src: str, cutoff: int) -> tuple[int, int, int]:
    """Pass 1 over the whole export: (readable rows, newest plausible edit, implausible edits)."""
    # fetchall, not fetchone: DuckDB writes the rejects table only when the query completes.
    [(rows_ok, newest, bad_ts)] = con.sql(f"""
        SELECT count(*), max(ts) FILTER (WHERE ts <= {cutoff}), count(*) FILTER (WHERE ts > {cutoff})
        FROM (SELECT TRY_CAST(last_modified_t AS BIGINT) AS ts FROM {src})""").fetchall()
    if not rows_ok or newest is None:
        raise ValueError("Source has no readable rows with last_modified_t; refusing to write.")
    if bad_ts:
        log.warning("%d rows have last_modified_t in the future; ignored for dating", bad_ts)
    return rows_ok, newest, bad_ts


def rejected_lines(con: duckdb.DuckDBPyConnection) -> int:
    """Distinct source lines rejected so far, across every scan of this connection."""
    if not con.sql(f"SELECT 1 FROM duckdb_tables() WHERE table_name = {_lit(REJECTS)}").fetchall():
        return 0  # DuckDB creates the table lazily
    full = con.sql(
        f"SELECT count(*) FROM (SELECT scan_id FROM {REJECTS} GROUP BY scan_id "
        f"HAVING count(*) >= {REJECTS_LIMIT})"
    ).fetchall()[0][0]
    lines = con.sql(f"SELECT count(DISTINCT line) FROM {REJECTS}").fetchall()[0][0]
    if full:  # DuckDB logs one row per bad FIELD and stops at the cap: count no longer exact
        raise SourceFormatError(f">= {lines} malformed lines (reject log full)")
    return lines


def log_rejects(con: duckdb.DuckDBPyConnection) -> None:
    for line, kind, raw in con.sql(
        f"SELECT line, any_value(error_type), any_value(left(csv_line, 120)) FROM {REJECTS} "
        "GROUP BY line ORDER BY line LIMIT 5"
    ).fetchall():
        log.warning("malformed source line %s (%s): %r", line, kind, raw)


def stage_in_scope(con: duckdb.DuckDBPyConnection, src: str, countries: tuple[str, ...]) -> int:
    """Pass 2: in-scope rows, all 26 columns, into a temp table. Returns the row count.

    Exact tag match on OFF's canonical, comma-joined countries_tags ('en:india'); no trimming
    or case folding needed (M0), and no false hits like 'en:indian-ocean'.
    """
    cols = ", ".join(f'"{c}"' for c in BRONZE_COLUMNS)
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE in_scope AS SELECT {cols} FROM {src} "
        "WHERE list_has_any(string_split(countries_tags, ','), ?::VARCHAR[])",
        [list(countries)],
    )
    return con.sql("SELECT count(*) FROM in_scope").fetchall()[0][0]


def guard_immutable(con: duckdb.DuckDBPyConnection, target: Path, sha: str, force: bool) -> None:
    if not target.exists() or force:
        return
    meta = dict(
        con.sql(
            f"SELECT decode(key), decode(value) FROM parquet_kv_metadata({_lit(str(target))})"
        ).fetchall()
    )
    if meta.get("source_sha256") != sha:
        raise SnapshotConflictError(
            f"{target.name} already holds a different dump "
            f"(sha256 {str(meta.get('source_sha256'))[:12]}...). Use --force to replace it."
        )


def write_parquet(con: duckdb.DuckDBPyConnection, target: Path, meta: dict[str, str]) -> None:
    """in_scope -> temp file -> fsync -> atomic rename; the temp file never outlives a failure."""
    kv = ", ".join(f"{k}: {_lit(v)}" for k, v in meta.items())
    tmp = target.with_name(target.name + ".tmp")
    try:
        # ORDER BY ALL: a total order, so identical input gives an identical file.
        con.sql(
            f"COPY (SELECT * FROM in_scope ORDER BY ALL) TO {_lit(str(tmp))} "
            f"(FORMAT parquet, COMPRESSION zstd, KV_METADATA {{{kv}}})"
        )
        with tmp.open("rb") as fh:
            os.fsync(fh.fileno())  # data on disk before the rename makes it visible
        os.replace(tmp, target)  # atomic: readers see the old file or the new, never half
    finally:
        tmp.unlink(missing_ok=True)


def extract(
    settings: Settings, source: Path | None = None, *, force: bool = False, now: float | None = None
) -> ExtractResult:
    """Extract the configured country scope from the OFF export into one Bronze snapshot."""
    started = time.monotonic()
    source = source or settings.raw_csv
    if not source.exists():
        raise FileNotFoundError(f"{source} not found. See CLAUDE.md Commands to download it.")
    header = read_header(source)
    check_schema(header)
    src = source_relation(source, header)
    cutoff = int(now if now is not None else time.time()) + FUTURE_TOLERANCE_S
    with ThreadPoolExecutor(max_workers=1) as pool, duckdb.connect() as con:
        hashing = pool.submit(
            verify_and_hash, source
        )  # in parallel with pass 1 (zlib frees the GIL)
        con.execute(f"SET memory_limit = {_lit(settings.duckdb_memory_limit)}")
        con.execute(f"SET temp_directory = {_lit(str(settings.data_dir / 'tmp'))}")
        try:
            rows_ok, newest, bad_ts = scan_source(con, src, cutoff)
            scanned = rows_ok + rejected_lines(con)  # every line, readable or not
            in_scope = stage_in_scope(con, src, settings.countries)
        except duckdb.Error:
            hashing.result()  # a broken file is the real cause (DuckDB 2 trips on it first)
            raise
        # Pass 2 reads all 26 columns, so it can reject lines pass 1 accepted (e.g. bad UTF-8).
        malformed = rejected_lines(con)
        if malformed:
            log_rejects(con)
        sha = hashing.result()
        day = datetime.fromtimestamp(newest, UTC).date().isoformat()
        target = settings.bronze_dir / f"{scope_slug(settings.countries)}_raw_{day}.parquet"
        guard_immutable(con, target, sha, force)
        meta = {
            "bronze_schema_version": BRONZE_SCHEMA_VERSION, "snapshot_date": day,
            "countries": ",".join(settings.countries), "source_file": source.name,
            "source_sha256": sha, "rows_scanned": str(scanned), "rows_malformed": str(malformed),
            "rows_bad_modified_t": str(bad_ts), "rows_in_scope": str(in_scope),
        }  # fmt: skip
        settings.bronze_dir.mkdir(parents=True, exist_ok=True)
        write_parquet(con, target, meta)
    return ExtractResult(
        target, day, settings.countries, sha, scanned, malformed, bad_ts, in_scope,
        round(time.monotonic() - started, 1),
    )  # fmt: skip


def peak_rss_mib() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(rss / (1 << 20) if sys.platform == "darwin" else rss / 1024, 1)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, help="OFF CSV export (default: settings.raw_csv)")
    parser.add_argument(
        "--force", action="store_true", help="replace a same-date snapshot from a different dump"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    result = extract(load_settings(), args.source, force=args.force)
    log.info(
        "bronze written: %s rows_in_scope=%d rows_scanned=%d rows_malformed=%d",
        result.snapshot.name, result.rows_in_scope, result.rows_scanned, result.rows_malformed,
    )  # fmt: skip
    print(
        json.dumps(
            {**asdict(result), "snapshot": str(result.snapshot), "peak_rss_mib": peak_rss_mib()}
        )
    )


if __name__ == "__main__":
    main()
