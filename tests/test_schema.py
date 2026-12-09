"""sql/schema.sql: idempotent, complete, and locked down (QUALITY_BAR M1)."""

from __future__ import annotations

import csv

import psycopg
import pytest

from tests.conftest import ROOT

SCHEMA = (ROOT / "sql" / "schema.sql").read_text()
ROLES_SHIM = (ROOT / "tests" / "sql" / "supabase_roles.sql").read_text()

MIN_PRODUCT = """
  insert into public.products (code, name, aisle, category, row_hash)
  values ('8901234567890', 'Amul Taaza Toned Milk', 'Dairy', 'Milk', 'h1')
"""


def apply(url: str, times: int = 1) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(ROLES_SHIM)
        for _ in range(times):
            conn.execute(SCHEMA)


def test_schema_applies_twice_without_error(fresh_db: str) -> None:
    apply(fresh_db, times=2)


def test_expected_tables_exist(fresh_db: str) -> None:
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "select tablename from pg_tables where schemaname = 'public'"
            ).fetchall()
        }
    assert {
        "products",
        "categories",
        "products_staging",
        "etl_runs",
        "dq_results",
        "rejected_records",
    } <= tables


def test_staging_has_same_columns_as_products(fresh_db: str) -> None:
    apply(fresh_db)
    q = """select column_name, data_type from information_schema.columns
           where table_schema = 'public' and table_name = %s order by ordinal_position"""
    with psycopg.connect(fresh_db) as conn:
        assert (
            conn.execute(q, ("products",)).fetchall()
            == conn.execute(q, ("products_staging",)).fetchall()
        )


def test_category_source_rejects_unknown_value(fresh_db: str) -> None:
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into public.products (code, name, aisle, category, row_hash, category_source)"
            " values ('1', 'x', 'Dairy', 'Milk', 'h', 'guess')"
        )


@pytest.mark.parametrize(
    "old_values",
    [
        "'name_rule', 'none'",  # before category_overrides
        "'name_rule', 'manual', 'none'",  # before cap_reroute (M6 review)
        "'name_rule', 'manual', 'cap_reroute', 'none'",  # before llm (M7c)
    ],
)
def test_category_source_gains_new_values_on_an_old_database(
    fresh_db: str, old_values: str
) -> None:
    """An older database gets 'manual', 'cap_reroute' and 'llm' added on the next apply."""
    old = SCHEMA.replace("'name_rule', 'manual', 'cap_reroute', 'llm', 'none'", old_values)
    assert old != SCHEMA
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute(ROLES_SHIM)
        conn.execute(old)
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        for i, source in enumerate(("manual", "cap_reroute", "llm")):
            conn.execute(
                "insert into public.products (code, name, aisle, category, row_hash, category_source)"
                " values (%s, 'x', 'Dairy', 'Milk', 'h', %s)",
                (str(i), source),
            )


def test_name_plus_brand_search_uses_its_trigram_index(fresh_db: str) -> None:
    """search_products' name + brand near-spelling branch must match the expression index
    exactly, or every word search scans the whole table (M6 review)."""
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        conn.execute("set enable_seqscan = off")
        plan = "\n".join(
            r[0]
            for r in conn.execute(
                "explain select code from public.products"
                " where (name || ' ' || coalesce(brand, '')) % 'freakin protein oats'"
            ).fetchall()
        )
    assert "idx_products_name_brand_trgm" in plan, plan
    # ...and search_products filters on that same expression (alias p.)
    assert "(p.name || ' ' || coalesce(p.brand, '')) % i.q" in SCHEMA


def test_full_text_and_typo_tolerant_search(fresh_db: str) -> None:
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        conn.execute(MIN_PRODUCT)
        fts = conn.execute(
            "select count(*) from public.products where search_vector @@ plainto_tsquery('english', 'toned milks')"
        ).fetchone()[0]
        trgm = conn.execute(
            "select count(*) from public.products where name % 'Amool Taza Toned Milk'"
        ).fetchone()[0]
    assert fts == 1, "stemming should match 'milks' to 'milk'"
    assert trgm == 1, "pg_trgm should tolerate typos like 'Amool'"


@pytest.mark.parametrize(
    ("table", "anon_can_read"),
    [
        ("products", True),
        ("categories", True),
        ("etl_runs", True),
        ("dq_results", True),
        ("products_staging", False),
        ("rejected_records", False),
    ],
)
def test_anon_role_access(fresh_db: str, table: str, anon_can_read: bool) -> None:
    """The web app's anon key may read serving tables only; staging/rejects stay private."""
    apply(fresh_db)
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute(MIN_PRODUCT)
        conn.execute("set role anon")
        if anon_can_read:
            conn.execute(f"select * from public.{table}").fetchall()
        else:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"select * from public.{table}").fetchall()


def test_anon_cannot_write_products(fresh_db: str) -> None:
    apply(fresh_db)
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute("set role anon")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(MIN_PRODUCT)


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_web_roles_have_exactly_select_on_serving_tables(fresh_db: str, role: str) -> None:
    """Supabase grants ALL by default (shim reproduces it). We must end with SELECT only:
    TRUNCATE in particular bypasses RLS, so a leftover grant would let anon wipe products."""
    apply(fresh_db)
    q = """select table_name, privilege_type from information_schema.role_table_grants
           where grantee = %s and table_schema = 'public' order by 1, 2"""
    with psycopg.connect(fresh_db) as conn:
        grants = conn.execute(q, (role,)).fetchall()
    assert grants == [
        ("categories", "SELECT"),
        ("dq_results", "SELECT"),
        ("etl_runs", "SELECT"),
        ("products", "SELECT"),
        ("reject_reason_counts", "SELECT"),  # M6 Data Health: counts only, never payloads
        ("shelf_health", "SELECT"),  # M6 Data Health
    ]


def test_staging_accepts_bad_rows_so_audits_can_catch_them(fresh_db: str) -> None:
    """NULL keys and duplicate codes must land in staging (audit gates report them)."""
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        conn.execute("insert into public.products_staging (code, name) values (null, null)")
        conn.execute("insert into public.products_staging (code) values ('1'), ('1')")
        assert conn.execute("select count(*) from public.products_staging").fetchone()[0] == 3


def test_staging_has_no_indexes(fresh_db: str) -> None:
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        n = conn.execute(
            "select count(*) from pg_indexes where tablename = 'products_staging'"
        ).fetchone()[0]
    assert n == 0


def test_categories_default_sort_rejects_unknown_value(fresh_db: str) -> None:
    """The web app switches on default_sort, so an unexpected value must never be stored."""
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into public.categories (category, aisle, is_liquid, display_order, default_sort)"
            " values ('Milk', 'Dairy', true, 10, 'tastiest_first')"
        )


def test_categories_matches_the_seed(fresh_db: str) -> None:
    """Every row of the dbt seed loads into the serving table as-is (M4 publishes it)."""
    apply(fresh_db)
    with (ROOT / "transform/seeds/categories.csv").open() as fh:
        rows = [
            (
                r["category"],
                r["aisle"],
                r["is_liquid"] == "true",
                int(r["display_order"]),
                r["default_sort"] or None,
            )
            for r in csv.DictReader(fh)
        ]
    with psycopg.connect(fresh_db) as conn:
        conn.cursor().executemany(
            "insert into public.categories (category, aisle, is_liquid, display_order, default_sort)"
            " values (%s, %s, %s, %s, %s)",
            rows,
        )
        assert conn.execute("select count(*) from public.categories").fetchone()[0] == len(rows)


def test_categories_display_order_swap_in_one_transaction(fresh_db: str) -> None:
    """M4 re-publishes shelves; swapping two display orders must not fail mid-transaction."""
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        conn.execute(
            "insert into public.categories (category, aisle, is_liquid, display_order)"
            " values ('Curd', 'Dairy', false, 20), ('Yogurt', 'Dairy', false, 22)"
        )
        conn.commit()
        conn.execute("update public.categories set display_order = 22 where category = 'Curd'")
        conn.execute("update public.categories set display_order = 20 where category = 'Yogurt'")
        conn.commit()  # uniqueness is checked here, after both rows changed
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("update public.categories set display_order = 20 where category = 'Curd'")
            conn.commit()


def test_old_default_sort_check_is_migrated(fresh_db: str) -> None:
    """A database created before kcal_asc (production) gets the wider CHECK on the next apply."""
    apply(fresh_db)
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute("alter table public.categories drop constraint categories_default_sort_check")
        conn.execute(
            "alter table public.categories add constraint categories_default_sort_check"
            " check (default_sort in ('protein_desc', 'fibre_desc', 'sugar_asc', 'sodium_asc'))"
        )
    apply(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        conn.execute(
            "insert into public.categories (category, aisle, is_liquid, display_order, default_sort)"
            " values ('Milk', 'Dairy', true, 10, 'kcal_asc')"
        )
