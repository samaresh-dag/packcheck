"""Do two Bronze snapshot files hold the same snapshot, whatever wrote them?

    uv run python scripts/same_bronze.py ARCHIVED LOCAL     # exit 0 = same, 1 = different

The bytes of a Parquet file also depend on the DuckDB version that wrote it (1.5.6 and 2.0.1
write the same rows differently), so scripts/bronze_release.sh asks this when the bytes differ.
Same snapshot = same source export (sha256) and scope, same columns, same rows with duplicates
counted. Anything else, an unreadable file included, is a difference.
"""

from __future__ import annotations

import sys

import duckdb

# Provenance that must agree. Left out: source_file (only a name) and rows_bad_modified_t
# (counts timestamps ahead of the run's own clock, so a later run of one dump may differ).
SAME_KEYS = (
    "source_sha256",
    "bronze_schema_version",
    "snapshot_date",
    "countries",
    "rows_scanned",
    "rows_malformed",
    "rows_in_scope",
)


def difference(archived: str, local: str) -> str | None:
    """Why the two files are not the same snapshot; None when they are."""
    with duckdb.connect() as con:
        con.execute("SET memory_limit = '1GB'")
        metas, columns = [], []
        for path in (archived, local):
            kv = "SELECT decode(key), decode(value) FROM parquet_kv_metadata(?)"
            metas.append(dict(con.execute(kv, [path]).fetchall()))
            described = con.execute("DESCRIBE SELECT * FROM read_parquet(?)", [path]).fetchall()
            columns.append([row[:2] for row in described])
        for key in SAME_KEYS:
            a, b = (m.get(key) for m in metas)
            if a is None or a != b:  # missing provenance proves nothing
                return f"{key}: archived {a}, local {b}"
        if columns[0] != columns[1]:
            return "the columns differ"
        only = "SELECT count(*) FROM (FROM read_parquet(?) EXCEPT ALL FROM read_parquet(?))"
        [(gone,)] = con.execute(only, [archived, local]).fetchall()
        [(new,)] = con.execute(only, [local, archived]).fetchall()
        return f"{gone} rows only in the archive, {new} only here" if gone or new else None


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        why = difference(sys.argv[1], sys.argv[2])
    except duckdb.Error as exc:
        why = f"cannot compare: {exc}"
    if why:
        print(why, file=sys.stderr)
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main())
