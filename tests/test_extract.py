"""pipeline.extract: Bronze = in-scope rows, projected columns, raw text, dated, idempotent.

Expected values come from an independent plain-Python parse of the fixture (`oracle`), not
from DuckDB, so a bug in the extract SQL can't also produce the "expected" answer.
"""

from __future__ import annotations

import gzip
import hashlib
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest

from pipeline import extract as extract_module
from pipeline.config import Settings
from pipeline.extract import (
    BRONZE_COLUMNS,
    SnapshotConflictError,
    SourceIntegrityError,
    SourceSchemaError,
    extract,
    scope_slug,
)

FIXTURE = Path(__file__).parent / "fixtures" / "off_sample.tsv"


def oracle(countries: tuple[str, ...] = ("en:india",)) -> tuple[list[str], list[dict]]:
    """Plain-Python parse: (header, in-scope rows as {col: value or None})."""
    lines = FIXTURE.read_bytes().decode("utf-8").split("\n")
    header = lines[0].split("\t")
    rows = [dict(zip(header, ln.split("\t"), strict=True)) for ln in lines[1:] if ln]
    keep = [r for r in rows if set(r["countries_tags"].split(",")) & set(countries)]
    return header, [{c: (r[c] or None) for c in BRONZE_COLUMNS} for r in keep]


def all_rows() -> list[dict]:
    header, _ = oracle()
    lines = [ln for ln in FIXTURE.read_text("utf-8").split("\n")[1:] if ln]
    return [dict(zip(header, ln.split("\t"), strict=True)) for ln in lines]


def read_parquet(path: Path) -> tuple[list[tuple[str, str]], list[dict]]:
    con = duckdb.connect()
    rel = con.sql(f"SELECT * FROM read_parquet('{path}')")
    schema = list(zip(rel.columns, [str(t) for t in rel.types], strict=True))
    return schema, [dict(zip(rel.columns, r, strict=True)) for r in rel.fetchall()]


def kv(path: Path) -> dict[str, str]:
    con = duckdb.connect()
    q = f"SELECT decode(key), decode(value) FROM parquet_kv_metadata('{path}')"
    return dict(con.sql(q).fetchall())


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path)


def test_snapshot_is_in_scope_rows_with_raw_values_unchanged(settings: Settings) -> None:
    result = extract(settings, FIXTURE)
    _, expected = oracle()
    _, got = read_parquet(result.snapshot)
    key = lambda r: tuple(str(v) for v in r.values())  # noqa: E731
    assert sorted(got, key=key) == sorted(expected, key=key)  # every value byte-for-byte
    assert result.rows_in_scope == len(expected) > 0


def test_non_india_rows_are_excluded(settings: Settings) -> None:
    foreign = {r["code"] for r in all_rows() if "en:india" not in r["countries_tags"].split(",")}
    assert len(foreign) >= 6  # the fixture's France/US negative cases
    _, got = read_parquet(extract(settings, FIXTURE).snapshot)
    assert foreign.isdisjoint({r["code"] for r in got})


def test_projects_exactly_bronze_columns_as_text(settings: Settings) -> None:
    schema, _ = read_parquet(extract(settings, FIXTURE).snapshot)
    assert schema == [(c, "VARCHAR") for c in BRONZE_COLUMNS]


def test_snapshot_named_by_scope_and_newest_edit_in_the_data(settings: Settings) -> None:
    newest = max(int(r["last_modified_t"]) for r in all_rows())
    day = datetime.fromtimestamp(newest, UTC).date().isoformat()
    result = extract(settings, FIXTURE)
    assert result.snapshot == settings.bronze_dir / f"india_raw_{day}.parquet"
    assert result.snapshot_date == day


def test_rerun_overwrites_with_identical_bytes(settings: Settings) -> None:
    first = extract(settings, FIXTURE).snapshot
    digest = hashlib.sha256(first.read_bytes()).hexdigest()
    second = extract(settings, FIXTURE).snapshot
    assert second == first
    assert hashlib.sha256(second.read_bytes()).hexdigest() == digest
    assert [p.name for p in settings.bronze_dir.iterdir()] == [first.name]  # no dupes, no .tmp


def test_provenance_travels_inside_the_file(settings: Settings) -> None:
    result = extract(settings, FIXTURE)
    meta = kv(result.snapshot)
    assert meta["source_sha256"] == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert meta["rows_scanned"] == str(len(all_rows())) == str(result.rows_scanned)
    assert meta["rows_in_scope"] == str(result.rows_in_scope)
    assert meta["rows_malformed"] == "0"
    assert meta["rows_bad_modified_t"] == "0"
    assert meta["countries"] == "en:india"
    assert meta["bronze_schema_version"] == "1"


def test_malformed_lines_are_counted_not_loaded_or_fatal(
    settings: Settings, tmp_path: Path
) -> None:
    lines = FIXTURE.read_text("utf-8").split("\n")
    ncols = len(lines[0].split("\t"))
    short = "999\tbroken line"  # e.g. a product name containing a raw newline
    long = "\t".join(["998"] + ["en:india"] * ncols)  # one field too many
    bad = tmp_path / "bad.tsv"
    bad.write_text("\n".join([*lines[:-1], short, long, ""]), "utf-8")
    result = extract(settings, bad)
    assert result.rows_malformed == 2
    assert result.rows_scanned == len(all_rows()) + 2
    assert result.rows_in_scope == len(oracle()[1])  # the bad lines were not padded in


def test_missing_source_column_fails_fast(settings: Settings, tmp_path: Path) -> None:
    text = FIXTURE.read_text("utf-8")
    drifted = tmp_path / "drifted.tsv"
    drifted.write_text(text.replace("\tfiber_100g\t", "\tfibre_100g\t", 1), "utf-8")
    with pytest.raises(SourceSchemaError, match="fiber_100g"):
        extract(settings, drifted)
    assert not settings.bronze_dir.exists() or not any(settings.bronze_dir.iterdir())


def test_empty_source_refuses_to_write(settings: Settings, tmp_path: Path) -> None:
    empty = tmp_path / "empty.tsv"
    empty.write_text(FIXTURE.read_text("utf-8").split("\n")[0] + "\n", "utf-8")
    with pytest.raises(ValueError, match="no readable rows"):
        extract(settings, empty)


def test_missing_source_file_has_a_clear_error(settings: Settings) -> None:
    with pytest.raises(FileNotFoundError, match=r"CLAUDE\.md"):
        extract(settings)


def test_country_scope_is_configuration(tmp_path: Path) -> None:
    scope = ("en:united-states", "en:france")
    result = extract(Settings(data_dir=tmp_path, countries=scope), FIXTURE)
    _, expected = oracle(scope)
    assert result.snapshot.name.startswith("france+united-states_raw_")
    assert result.rows_in_scope == len(expected) > 0


def test_scope_slug_is_order_independent() -> None:
    assert scope_slug(("en:india",)) == "india"
    assert scope_slug(("en:united-states", "en:india")) == scope_slug(
        ("en:india", "en:united-states")
    )


def test_too_many_malformed_lines_fail_instead_of_undercounting(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pipeline.extract as ex

    monkeypatch.setattr(ex, "REJECTS_LIMIT", 500)  # ~2 short lines' worth of field errors
    lines = FIXTURE.read_text("utf-8").split("\n")
    broken = tmp_path / "broken.tsv"
    broken.write_text("\n".join([*lines[:-1], *(f"9{i}\tbroken" for i in range(10)), ""]), "utf-8")
    with pytest.raises(ex.SourceFormatError):
        extract(settings, broken)


# --- Reviewer findings (M2 review): each test below failed, or could not be written, before the fix.


def _india_line_with(field: str, value: bytes) -> bytes:
    """The fixture with one India row's `field` replaced by raw bytes."""
    lines = FIXTURE.read_bytes().split(b"\n")
    idx = lines[0].split(b"\t").index(field.encode())
    i = next(k for k, ln in enumerate(lines[1:], 1) if b"en:india" in ln)
    cols = lines[i].split(b"\t")
    cols[idx] = value
    lines[i] = b"\t".join(cols)
    return b"\n".join(lines)


def test_gzip_source_gives_the_same_rows_as_plain(settings: Settings, tmp_path: Path) -> None:
    gz = tmp_path / "off.tsv.gz"
    gz.write_bytes(gzip.compress(FIXTURE.read_bytes()))
    result = extract(settings, gz)
    assert result.source_sha256 == hashlib.sha256(gz.read_bytes()).hexdigest()
    assert result.rows_in_scope == len(oracle()[1])


def test_truncated_gzip_fails_and_writes_nothing(settings: Settings, tmp_path: Path) -> None:
    """F2: DuckDB 1 reads a cut-off gzip without error; the extract must not."""
    body = FIXTURE.read_bytes()
    data = gzip.compress(body + b"".join([body.split(b"\n", 1)[1]] * 20))
    gz = tmp_path / "cut.tsv.gz"
    gz.write_bytes(data[: len(data) // 2])
    with pytest.raises(SourceIntegrityError, match="truncated or corrupt"):
        extract(settings, gz)
    assert not settings.bronze_dir.exists() or not any(settings.bronze_dir.iterdir())


@pytest.mark.parametrize(
    ("cut", "expected"), [(True, SourceIntegrityError), (False, duckdb.IOException)]
)
def test_a_duckdb_error_is_blamed_on_the_file_only_when_the_file_is_broken(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: bool, expected: type
) -> None:
    """DuckDB 2 raises on a cut-off gzip before our own check has finished reading the file."""
    data = gzip.compress(FIXTURE.read_bytes())
    gz = tmp_path / "source.tsv.gz"
    gz.write_bytes(data[: len(data) // 2] if cut else data)

    def failing_scan(*_: object) -> None:
        raise duckdb.IOException("Unexpected end of GZIP stream")

    monkeypatch.setattr(extract_module, "scan_source", failing_scan)
    with pytest.raises(expected):
        extract(settings, gz)
    assert not settings.bronze_dir.exists()


def test_bad_value_in_a_kept_column_is_counted_not_silently_dropped(
    settings: Settings, tmp_path: Path
) -> None:
    """F1: invalid UTF-8 only fails when pass 2 reads product_name; it must still be counted."""
    bad = tmp_path / "utf8.tsv"
    bad.write_bytes(_india_line_with("product_name", b"bad\xff\xfename"))
    result = extract(settings, bad)
    assert result.rows_in_scope == len(oracle()[1]) - 1
    assert result.rows_malformed == 1
    assert result.rows_scanned == len(all_rows())  # every line still counted exactly once


def test_future_timestamp_does_not_date_or_crash_the_snapshot(
    settings: Settings, tmp_path: Path
) -> None:
    """F4: one bogus last_modified_t must not rename the dump (2100-01-01) or crash (year 33658)."""
    day = extract(settings, FIXTURE).snapshot_date
    for bogus in (b"4102444800", b"999999999999"):
        src = tmp_path / f"future_{bogus.decode()}.tsv"
        src.write_bytes(_india_line_with("last_modified_t", bogus))
        result = extract(Settings(data_dir=tmp_path / bogus.decode()), src)
        assert result.snapshot_date == day
        assert result.rows_bad_modified_t == 1
        assert result.rows_in_scope == len(oracle()[1])  # the row itself is kept


def test_different_dump_cannot_silently_replace_a_snapshot(
    settings: Settings, tmp_path: Path
) -> None:
    """F3: same date + different source sha256 -> refuse, unless forced."""
    first = extract(settings, FIXTURE).snapshot
    original = first.read_bytes()
    edited = tmp_path / "edited.tsv"
    edited.write_bytes(_india_line_with("product_name", b"Renamed product"))
    with pytest.raises(SnapshotConflictError, match="different dump"):
        extract(settings, edited)
    assert first.read_bytes() == original  # the good snapshot is untouched
    assert extract(settings, edited, force=True).snapshot == first
    assert first.read_bytes() != original
