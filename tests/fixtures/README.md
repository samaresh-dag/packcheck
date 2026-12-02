# Test fixtures

`off_sample.tsv` holds 763 real rows copied byte-for-byte from the Open Food Facts CSV export, chosen by `scripts/make_fixture.py`. About 210 cover every edge case in DESIGN.md (rejects, kJ-only rows, palm-oil states, odd barcodes, non-India rows, and so on). The rest are the golden-set products (`transform/seeds/golden_categories.csv`), so CI can measure classification precision.

Data © Open Food Facts contributors, licensed under the [Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/1-0/). Source: https://world.openfoodfacts.org

To regenerate it (rows change when the upstream dump changes): `uv run python -m scripts.make_fixture`
