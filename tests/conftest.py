"""Shared fixtures.

Schema tests need a real Postgres. Set PACKCHECK_TEST_DB_URL (an admin connection that may
CREATE DATABASE). Locally: `scripts/test_db.sh start`. In CI a postgres:17 service provides it.
If the variable is missing: skip locally, but FAIL in CI so a misconfigured pipeline can't
pass by silently skipping the most important tests.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_TSV = ROOT / "tests" / "fixtures" / "off_sample.tsv"


@pytest.fixture(scope="session")
def admin_db_url() -> str:
    url = os.environ.get("PACKCHECK_TEST_DB_URL")
    if url:
        return url
    if os.environ.get("CI"):
        pytest.fail("PACKCHECK_TEST_DB_URL must be set in CI (postgres service missing?)")
    pytest.skip("PACKCHECK_TEST_DB_URL not set; run scripts/test_db.sh start")


@pytest.fixture
def fresh_db(admin_db_url: str) -> Iterator[str]:
    """A brand-new, empty database per test; dropped afterwards. Yields its URL."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    name = f"packcheck_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(admin_db_url, autocommit=True) as admin:
        admin.execute(f'create database "{name}"')
    try:
        yield make_conninfo(**{**conninfo_to_dict(admin_db_url), "dbname": name})
    finally:
        with psycopg.connect(admin_db_url, autocommit=True) as admin:
            admin.execute(f'drop database if exists "{name}" with (force)')
