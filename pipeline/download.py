"""Fetch the OFF CSV export: a cheap HEAD to see if it changed, then a streamed, verified GET.

Standard library only. The file is streamed to `<dest>.part` in 1 MiB chunks (memory stays flat
for a 1.5 GB file), its size is checked against Content-Length, and only then renamed into place,
so a dropped connection can never leave a short file that looks complete. Gzip integrity and
the sha256 are checked later by extract (M2).
"""

from __future__ import annotations

import logging
import os
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

USER_AGENT = "PackCheck-ETL/0.1 (open-source data pipeline; one download per day)"
CHUNK = 1 << 20
TIMEOUT_S = 60  # per socket operation, not for the whole download
DEADLINE_S = 20 * 60  # whole file; ~3 min is normal, and the job times out at 45
RETRIES = 3


class DownloadError(Exception):
    """The export could not be fetched completely."""


@dataclass(frozen=True)
class Remote:
    """What the server says about the export, without downloading it."""

    version: str | None  # ETag, else Last-Modified: whatever identifies this export
    size: int | None


@dataclass(frozen=True)
class Download:
    path: Path
    version: str | None
    bytes: int
    seconds: float


def _version(headers: object) -> str | None:
    etag = headers.get("ETag")  # type: ignore[attr-defined]
    modified = headers.get("Last-Modified")  # type: ignore[attr-defined]
    return etag or (f"last-modified:{modified}" if modified else None)


def _request(url: str, method: str) -> urllib.request.Request:
    return urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})


def _retry[T](what: str, fn: Callable[[], T], retries: int, sleep: Callable[[float], None]) -> T:
    """Backoff 10 s, 20 s, ...: one network blip shouldn't fail a day."""
    for attempt in range(1, retries + 1):
        try:
            return fn()
        except (OSError, DownloadError) as e:  # URLError and timeouts are OSErrors
            if attempt == retries:
                raise DownloadError(f"{what}: {e} (after {retries} attempts)") from e
            log.warning("%s attempt %d failed (%s); retrying", what, attempt, e)
            sleep(10 * attempt)
    raise AssertionError("unreachable")


def _head_once(url: str) -> Remote:
    with urllib.request.urlopen(_request(url, "HEAD"), timeout=TIMEOUT_S) as resp:
        size = resp.headers.get("Content-Length")
        return Remote(_version(resp.headers), int(size) if size else None)


def head(
    url: str, *, retries: int = RETRIES, sleep: Callable[[float], None] = time.sleep
) -> Remote:
    return _retry(f"HEAD {url}", lambda: _head_once(url), retries, sleep)


def _fetch_once(url: str, dest: Path) -> tuple[str | None, int]:
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(_request(url, "GET"), timeout=TIMEOUT_S) as resp:
            expected = resp.headers.get("Content-Length")
            written, deadline = 0, time.monotonic() + DEADLINE_S
            with part.open("wb") as out:
                while chunk := resp.read(CHUNK):
                    out.write(chunk)
                    written += len(chunk)
                    if time.monotonic() > deadline:  # a trickling server, not a dead one
                        raise DownloadError(f"slower than {DEADLINE_S} s; {written} bytes so far")
                out.flush()
                os.fsync(out.fileno())
            if expected is not None and written != int(expected):
                raise DownloadError(f"got {written} of {expected} bytes")
            os.replace(part, dest)  # complete file appears atomically, or not at all
            # the GET's own version: the export may have changed since the HEAD
            return _version(resp.headers), written
    finally:
        part.unlink(missing_ok=True)


def download(
    url: str,
    dest: Path,
    *,
    retries: int = RETRIES,
    sleep: Callable[[float], None] = time.sleep,
) -> Download:
    """Streamed GET with retries; the timer includes retries (what a run actually spends)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    version, size = _retry(f"GET {url}", lambda: _fetch_once(url, dest), retries, sleep)
    return Download(dest, version, size, round(time.monotonic() - started, 1))
