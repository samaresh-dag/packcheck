"""Single source of pipeline settings.

Country scope is config, not code: going from India to India + US later is an env var
change (PACKCHECK_COUNTRIES), not a rewrite. See DESIGN.md §14 "Country scope".
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OFF_CSV_URL = "https://static.openfoodfacts.org/data/en.openfoodfacts.org.products.csv.gz"

# OFF country tags look like "en:india", "en:united-states".
_COUNTRY_TAG = re.compile(r"^en:[a-z]+(?:-[a-z]+)*$")


def parse_countries(raw: str) -> tuple[str, ...]:
    """'en:india, en:united-states' -> ('en:india', 'en:united-states'). Order kept, dupes dropped."""
    tags = [t.strip().lower() for t in raw.split(",") if t.strip()]
    if not tags:
        raise ValueError("PACKCHECK_COUNTRIES must name at least one country tag")
    bad = [t for t in tags if not _COUNTRY_TAG.match(t)]
    if bad:
        raise ValueError(f"Not OFF country tags (expected like 'en:india'): {bad}")
    return tuple(dict.fromkeys(tags))


@dataclass(frozen=True)
class Settings:
    countries: tuple[str, ...] = ("en:india",)
    data_dir: Path = ROOT / "data"
    duckdb_memory_limit: str = "2GB"
    source_url: str = OFF_CSV_URL
    # source_volume audit gate (DESIGN §9): fewer in-scope rows means a truncated or broken dump.
    # India has ~26.5k; the CI fixture has a few hundred, so tests lower it.
    min_source_rows: int = 10_000

    @property
    def raw_csv(self) -> Path:
        return self.data_dir / "raw" / "off_products.csv.gz"

    @property
    def bronze_dir(self) -> Path:
        return self.data_dir / "bronze"

    @property
    def warehouse(self) -> Path:
        """DuckDB file dbt builds Silver/Gold into (ephemeral; rebuilt every run)."""
        return self.data_dir / "packcheck.duckdb"


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Build Settings from environment variables, falling back to defaults."""
    env = dict(os.environ) if env is None else env
    kwargs: dict = {}
    if "PACKCHECK_COUNTRIES" in env:
        kwargs["countries"] = parse_countries(env["PACKCHECK_COUNTRIES"])
    if "PACKCHECK_DATA_DIR" in env:
        kwargs["data_dir"] = Path(env["PACKCHECK_DATA_DIR"]).resolve()
    if "PACKCHECK_DUCKDB_MEMORY_LIMIT" in env:
        kwargs["duckdb_memory_limit"] = env["PACKCHECK_DUCKDB_MEMORY_LIMIT"]
    if "PACKCHECK_MIN_SOURCE_ROWS" in env:
        kwargs["min_source_rows"] = int(env["PACKCHECK_MIN_SOURCE_ROWS"])
    return Settings(**kwargs)
