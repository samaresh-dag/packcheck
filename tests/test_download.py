"""pipeline/download.py against a real local HTTP server (no network, no mocks of urllib)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from pipeline import download

BODY = b"code\tproduct_name\n" * 50_000  # ~0.9 MB: several chunks


class Handler(BaseHTTPRequestHandler):
    mode = "ok"  # ok | truncated | flaky | no_etag
    gets = 0

    def _headers(self, length: int) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(length))
        if type(self).mode != "no_etag":
            self.send_header("ETag", '"v1"')
        self.send_header("Last-Modified", "Sun, 29 Nov 2026 10:18:00 GMT")
        self.end_headers()

    heads = 0

    def do_HEAD(self) -> None:
        cls = type(self)
        cls.heads += 1
        if cls.mode == "flaky" and cls.heads == 1:
            self.connection.close()
            return
        self._headers(len(BODY))

    def do_GET(self) -> None:
        cls = type(self)
        cls.gets += 1
        if cls.mode == "flaky" and cls.gets == 1:
            self.connection.close()  # connection reset before any response
            return
        self._headers(len(BODY))
        # truncated: promise the whole body, send half, hang up
        self.wfile.write(BODY[: len(BODY) // 2] if cls.mode == "truncated" else BODY)

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[str]:
    Handler.mode, Handler.gets, Handler.heads = "ok", 0, 0
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/off.csv.gz"
    httpd.shutdown()


def no_sleep(_: float) -> None:
    pass


def test_head_reads_version_and_size(server: str) -> None:
    assert download.head(server) == download.Remote('"v1"', len(BODY))


def test_last_modified_is_the_fallback_version(server: str) -> None:
    Handler.mode = "no_etag"
    assert download.head(server).version == "last-modified:Sun, 29 Nov 2026 10:18:00 GMT"


def test_download_streams_the_whole_file(server: str, tmp_path: Path) -> None:
    got = download.download(server, tmp_path / "raw" / "off.csv.gz", sleep=no_sleep)
    assert got.path.read_bytes() == BODY
    assert (got.version, got.bytes) == ('"v1"', len(BODY))
    assert not list(tmp_path.rglob("*.part"))


def test_truncated_body_never_becomes_the_file(server: str, tmp_path: Path) -> None:
    """A short read must fail loudly, and must not leave a short file where extract looks."""
    Handler.mode = "truncated"
    dest = tmp_path / "off.csv.gz"
    with pytest.raises(download.DownloadError):
        download.download(server, dest, retries=2, sleep=no_sleep)
    assert not dest.exists() and not list(tmp_path.glob("*.part"))
    assert Handler.gets == 2  # retried


def test_one_network_blip_is_retried(server: str, tmp_path: Path) -> None:
    Handler.mode = "flaky"
    waits: list[float] = []
    got = download.download(server, tmp_path / "off.csv.gz", sleep=waits.append)
    assert got.path.read_bytes() == BODY and waits == [10]


def test_an_old_file_is_replaced_only_by_a_complete_one(server: str, tmp_path: Path) -> None:
    dest = tmp_path / "off.csv.gz"
    dest.write_bytes(b"yesterday")
    Handler.mode = "truncated"
    with pytest.raises(download.DownloadError):
        download.download(server, dest, retries=1, sleep=no_sleep)
    assert dest.read_bytes() == b"yesterday"


def test_head_is_retried_too(server: str) -> None:
    Handler.mode = "flaky"
    waits: list[float] = []
    assert download.head(server, sleep=waits.append).version == '"v1"' and waits == [10]


def test_a_trickling_server_hits_the_deadline(
    server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "DEADLINE_S", -1)  # already past the deadline after chunk 1
    with pytest.raises(download.DownloadError, match="slower than"):
        download.download(server, tmp_path / "off.csv.gz", retries=1, sleep=no_sleep)
    assert not list(tmp_path.iterdir())
