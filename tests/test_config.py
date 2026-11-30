"""pipeline.config: country scope is configuration, validated up front."""

from __future__ import annotations

from pathlib import Path

import pytest

from pipeline.config import load_settings, parse_countries


def test_default_scope_is_india() -> None:
    assert load_settings(env={}).countries == ("en:india",)


def test_countries_from_env_are_normalised_and_deduped() -> None:
    s = load_settings(env={"PACKCHECK_COUNTRIES": " EN:India, en:united-states ,en:india"})
    assert s.countries == ("en:india", "en:united-states")


@pytest.mark.parametrize("raw", ["", " , ", "india", "en:India!", "fr:france"])
def test_invalid_country_config_fails_fast(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_countries(raw)


def test_data_dir_override(tmp_path: Path) -> None:
    s = load_settings(env={"PACKCHECK_DATA_DIR": str(tmp_path)})
    assert s.raw_csv == tmp_path / "raw" / "off_products.csv.gz"
    assert s.bronze_dir == tmp_path / "bronze"
