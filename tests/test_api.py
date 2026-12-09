"""M6 read API in sql/schema.sql, called exactly as the web app calls it: as the anon role."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from tests.conftest import ROOT

SCHEMA = (ROOT / "sql" / "schema.sql").read_text()
ROLES = (ROOT / "tests" / "sql" / "supabase_roles.sql").read_text()

# (code, name, brand, category, protein, sugar, sodium, incomplete, active, red, unknown, warnings)
PRODUCTS = [
    (
        "8901000000001",
        "High Protein Paneer",
        "Farm Connect",
        "Paneer",
        31,
        None,
        None,
        False,
        True,
        [],
        ["high_sodium"],
        [],
    ),
    ("8901000000002", "Malai Paneer", "Amul", "Paneer", 18, 1, 20, False, True, [], [], []),
    ("8901000000003", "Low Fat Paneer", "iD", "Paneer", 28, 0, 122, False, True, [], [], []),
    ("8901000000004", "Paneer Cubes", "Gowardhan", "Paneer", None, 1, 30, False, True, [], [], []),
    (
        "8901000000005",
        "Fresh Paneer",
        "Nandini",
        "Paneer",
        20,
        1,
        25,
        False,
        True,
        ["high_sat_fat"],
        [],
        [],
    ),
    ("8901000000006", "Old Paneer", "Gone", "Paneer", 40, 1, 25, False, False, [], [], []),
    ("8901000000007", "Mystery Paneer", "Anon", "Paneer", None, None, None, True, True, [], [], []),
    (
        "0012345678905",
        "Masala Noodles",
        "Maggi",
        "Noodles",
        8,
        2,
        0,
        False,
        True,
        [],
        ["high_sodium"],
        ["implausible_low_sodium"],
    ),
    (
        "8901000000009",
        "Atta Noodles",
        "Maggi",
        "Noodles",
        9,
        2,
        900,
        False,
        True,
        ["high_sodium"],
        [],
        [],
    ),
    ("8901000000010", "Idiyappam", "Adyar", "Noodles", 6, 0, 5, False, True, [], [], []),
    (
        "8901000000013",
        "Birthday Cake Protein Oats",
        "Freaking Protein Oats",
        "Oats",
        28.6,
        3.9,
        260,
        False,
        True,
        [],
        [],
        [],
    ),
    # a unit slip: 9 g typed for 9 mg -> 9,000 mg, untrusted (sodium ceiling, M6)
    (
        "8901000000012",
        "Salty Noodles",
        "Anon",
        "Noodles",
        8,
        2,
        9000,
        False,
        True,
        [],
        ["high_sodium"],
        ["implausible_high_sodium"],
    ),
]
COLS = ("code, name, brand, category, protein_100g, sugars_100g, sodium_mg_100g, is_incomplete,"
        " is_active, red_flags, unknown_flags, dq_warnings, aisle, row_hash")  # fmt: skip


@pytest.fixture
def api(fresh_db: str) -> Iterator[psycopg.Connection]:
    """A database with the schema and a few products; yields a connection acting as anon."""
    with psycopg.connect(fresh_db, autocommit=True) as admin:
        admin.execute(ROLES)
        admin.execute(SCHEMA)
        for p in PRODUCTS:
            admin.execute(
                f"insert into products ({COLS}) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                " %s, 'Dairy', 'h')",
                p,
            )
        # M6 family: a 500 g pack of the iD paneer (same label); the 100 g one represents it
        admin.execute(
            f"insert into products ({COLS}, family_id, family_size, is_family_rep)"
            " select '8901000000011', 'Low Fat Paneer 500g', brand, category, protein_100g,"
            " sugars_100g, sodium_mg_100g, is_incomplete, is_active, red_flags, unknown_flags,"
            " dq_warnings, aisle, row_hash, code, 2, false from products where code = '8901000000003'"
        )
        admin.execute(
            "update products set family_id = code, family_size = 2 where code = '8901000000003'"
        )
        # fibre for the fibre_desc case; one implausible sugar for the sugar_asc case
        admin.execute("update products set fiber_100g = 1.0 where code = '8901000000002'")
        admin.execute("update products set fiber_100g = 0.5 where code = '8901000000005'")
        admin.execute(
            "update products set dq_warnings = '{implausible_low_sugar}'"
            " where code = '8901000000002'"
        )
        # fat for the fat_asc sort and the multi-key tie-break (004 and 005 tie on sugar)
        # (the per-100 ml limit is 1.5 g), and 001 keeps fat NULL: unknown never passes
        admin.execute("update products set fat_100g = 25 where code = '8901000000002'")
        admin.execute(
            "update products set fat_100g = 2, is_liquid = true where code = '8901000000003'"
        )
        admin.execute("update products set fat_100g = 3.0 where code = '8901000000005'")
        admin.execute("update products set fat_100g = 1.0 where code = '8901000000004'")
        admin.execute(
            "insert into categories values ('Paneer', 'Dairy', false, 40, 'protein_desc'),"
            " ('Noodles', 'Breakfast & Staples', false, 170, 'sodium_asc')"
        )
        admin.execute(
            "insert into etl_runs (run_id, started_at, status)"
            " values ('00000000-0000-0000-0000-000000000001', now(), 'published')"
        )
        admin.execute(
            "insert into rejected_records (run_id, code, reason, payload) values"
            " ('00000000-0000-0000-0000-000000000001', '1', 'macro_out_of_range', '{\"secret\": 1}'),"
            " ('00000000-0000-0000-0000-000000000001', '2', 'macro_out_of_range', '{}'),"
            " ('00000000-0000-0000-0000-000000000001', '3', 'kcal_out_of_range', '{}')"
        )
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute("set role anon")
        yield conn


def codes(conn: psycopg.Connection, query: str, params: Any = ()) -> list[str]:
    return [r[0] for r in conn.execute(query, params).fetchall()]


def board(conn: psycopg.Connection, shelf: str, sort: str | list[str], **kw: Any) -> list[str]:
    """leaderboard() as the app calls it; `sort` is one key or a priority list of keys."""
    args = ", ".join(f"{k} => %({k})s" for k in kw)
    q = f"select code from leaderboard(%(shelf)s, %(sorts)s{', ' + args if args else ''})"
    return codes(
        conn, q, {"shelf": shelf, "sorts": [sort] if isinstance(sort, str) else sort, **kw}
    )


# --------------------------------------------------------------------------- leaderboard


def test_protein_leaderboard_ranks_known_values_only(api: psycopg.Connection) -> None:
    """NULL protein last; incomplete and inactive products never ranked (DESIGN §6.2, §7)."""
    assert board(api, "Paneer", "protein_desc") == [
        "8901000000001", "8901000000003", "8901000000005", "8901000000002", "8901000000004",
    ]  # fmt: skip


def test_subtype_filter_keeps_one_type_in_shelf_order(api: psycopg.Connection) -> None:
    """M7c: "whey protein" opens the shelf filtered to Whey. Order is still the whole shelf's;
    a product whose subtype is unknown (NULL) never matches a filter, and no filter shows all."""
    api.execute("reset role")
    api.execute(
        "update products set subtype = 'Whey' where code in ('8901000000001', '8901000000005')"
    )
    api.execute("update products set subtype = 'Plant' where code = '8901000000003'")
    api.execute("set role anon")
    full = board(api, "Paneer", "protein_desc")
    assert board(api, "Paneer", "protein_desc", sub="Whey") == [
        c for c in full if c in ("8901000000001", "8901000000005")
    ]
    assert board(api, "Paneer", "protein_desc", sub="Plant") == ["8901000000003"]
    assert board(api, "Paneer", "protein_desc", sub="Yeast") == []
    assert board(api, "Paneer", "protein_desc", sub=None) == full


def test_implausible_value_never_wins_an_ascending_sort(api: psycopg.Connection) -> None:
    """0 mg sodium flagged implausible sorts after every verified value, not first; and a unit
    slip (9,000 mg, flagged too high) is unknown too, not the saltiest real value."""
    assert board(api, "Noodles", "sodium_asc") == [
        "8901000000010",  # 5 mg
        "8901000000009",  # 900 mg
        "0012345678905",  # doubtful 0 mg
        "8901000000012",  # doubtful 9,000 mg
    ]


def test_strict_and_exclude_red_filters(api: psycopg.Connection) -> None:
    assert "8901000000001" not in board(api, "Paneer", "protein_desc", strict=True)
    assert "8901000000005" not in board(api, "Paneer", "protein_desc", exclude_red=True)


def test_a_label_with_too_little_energy_is_never_ranked(api: psycopg.Connection) -> None:
    """User report: a per-serving ghee label at 5 g fat topped "least fat". It stays
    searchable, but no leaderboard and no rank."""
    api.execute(
        "reset role"
    )  # the fixture's owner, briefly (a 2nd connection has no password in CI)
    api.execute(
        "update products set dq_warnings = '{implausible_energy_density}' where code = '8901000000004'"
    )
    api.execute("set role anon")
    assert "8901000000004" not in board(api, "Paneer", "fat_asc")
    assert api.execute("select * from product_rank('8901000000004')").fetchall() == []
    assert "8901000000004" in codes(api, "select code from search_products('paneer cubes')")


def test_fat_sort_least_first_and_unknown_fat_last(api: psycopg.Connection) -> None:
    assert board(api, "Paneer", "fat_asc") == [
        "8901000000004", "8901000000003", "8901000000005", "8901000000002",  # 1, 2, 3, 25 g
        "8901000000001",  # fat unknown: last, never "least fat"
    ]  # fmt: skip


def test_energy_sort_least_kcal_first(api: psycopg.Connection) -> None:
    api.execute("reset role")  # the fixture's owner, briefly: give the paneers distinct energy
    api.execute(
        "update products set kcal_100g = 300 + right(code, 1)::int * 10 where category = 'Paneer'"
    )
    api.execute("set role anon")
    assert board(api, "Paneer", "kcal_asc")[:3] == [
        "8901000000001",
        "8901000000002",
        "8901000000003",
    ]
    assert board(api, "Paneer", ["kcal_asc", "protein_desc"])  # combinable like every sort


def test_second_sort_breaks_ties_on_the_first(api: psycopg.Connection) -> None:
    """004 and 005 both have 1 g sugar. Alone, the name decides ('Fresh…' < 'Paneer…');
    with fat as the 2nd key, 004 (1 g fat) beats 005 (3 g). The 1st key still rules: 003 (0 g
    sugar) stays first though it has more fat than 004."""
    assert board(api, "Paneer", "sugar_asc")[:3] == [
        "8901000000003",
        "8901000000005",
        "8901000000004",
    ]
    assert board(api, "Paneer", ["sugar_asc", "fat_asc"])[:3] == [
        "8901000000003", "8901000000004", "8901000000005",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "sorts",
    [[], ["fat_asc", "fat_asc"], ["protein_desc", None], ["protein_desc", "price_asc"],
     ["protein_desc", "fibre_desc", "sugar_asc", "sodium_asc", "fat_asc", "kcal_asc", "protein_desc"]],
)  # fmt: skip
def test_bad_sort_lists_are_errors_not_silent_defaults(
    api: psycopg.Connection, sorts: list[Any]
) -> None:
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        board(api, "Paneer", sorts)


def test_fibre_leaderboard_puts_unknown_fibre_last(api: psycopg.Connection) -> None:
    assert board(api, "Paneer", "fibre_desc") == [
        "8901000000002", "8901000000005",  # known fibre, most first
        "8901000000001", "8901000000003", "8901000000004",  # unknown, by name
    ]  # fmt: skip


def test_implausible_sugar_never_wins_lowest_sugar(api: psycopg.Connection) -> None:
    """Malai Paneer's 1 g sugar is flagged implausible: it ranks after every verified value
    (then by value, so it still precedes a product with no sugar figure at all)."""
    assert board(api, "Paneer", "sugar_asc") == [
        "8901000000003", "8901000000005", "8901000000004",  # verified: 0 g, 1 g, 1 g (by name)
        "8901000000002", "8901000000001",  # doubtful 1 g, then unknown
    ]  # fmt: skip


def test_null_filters_mean_off_and_null_sort_is_an_error(api: psycopg.Connection) -> None:
    assert len(board(api, "Paneer", "protein_desc", strict=None, exclude_red=None)) == 5
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        codes(api, "select code from leaderboard('Paneer', null)")


def test_product_rank_matches_the_leaderboard(api: psycopg.Connection) -> None:
    """Rank on the shelf's default sort, from the same ordering as leaderboard()."""
    full = board(api, "Paneer", "protein_desc")
    for i, code in enumerate(full, start=1):
        row = api.execute("select * from product_rank(%s)", [code]).fetchone()
        assert row == (i, len(full), "protein_desc")


@pytest.mark.parametrize("code", ["8901000000006", "8901000000007", "0000000000000"])
def test_product_rank_is_empty_for_inactive_incomplete_or_unknown(
    api: psycopg.Connection, code: str
) -> None:
    assert api.execute("select * from product_rank(%s)", [code]).fetchall() == []


def test_a_product_family_takes_one_leaderboard_row(api: psycopg.Connection) -> None:
    """Pack sizes of one product (M6): one row, ranked by the representative."""
    board_codes = board(api, "Paneer", "protein_desc")
    assert "8901000000003" in board_codes and "8901000000011" not in board_codes
    rank_rep = api.execute("select * from product_rank('8901000000003')").fetchone()
    assert api.execute("select * from product_rank('8901000000011')").fetchone() == rank_rep


def test_search_shows_a_family_once_but_finds_every_barcode(api: psycopg.Connection) -> None:
    found = codes(api, "select code from search_products('low fat paneer', 50)")
    assert "8901000000003" in found and "8901000000011" not in found
    assert codes(api, "select code from search_products('8901000000011')") == ["8901000000011"]


def test_unknown_sort_is_an_error_not_an_empty_list(api: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        board(api, "Paneer", "price_asc")


def test_row_cap(api: psycopg.Connection) -> None:
    assert len(board(api, "Paneer", "protein_desc", max_rows=2)) == 2
    assert len(board(api, "Paneer", "protein_desc", max_rows=10_000)) == 5  # capped at 200


# --------------------------------------------------------------------------- search


def test_search_by_words_and_typos(api: psycopg.Connection) -> None:
    assert "8901000000003" in codes(api, "select code from search_products('low fat paneer')")
    assert "8901000000010" in codes(api, "select code from search_products('idiyapam')")  # typo


@pytest.mark.parametrize(
    "typed",
    ["0012345678905", "012345678905", "12345678905"],
)
def test_search_by_barcode_tries_12_and_13_digit_forms(api: psycopg.Connection, typed: str) -> None:
    """A UPC-A scanned as 12 digits must find OFF's zero-padded 13-digit code."""
    assert codes(api, "select code from search_products(%s)", [typed])[:1] == ["0012345678905"]


@pytest.mark.parametrize("q", ["freakin protein oats", "freaking protein", "birthday cake oats"])
def test_search_finds_a_brand_word_typed_loosely(api: psycopg.Connection, q: str) -> None:
    """User report: "freakin protein oats" found nothing. The brand is "Freaking Protein Oats";
    "freakin" doesn't stem to "freak", so whole-word search misses and the near-spelling match
    must look at the brand too."""
    assert "8901000000013" in codes(api, "select code from search_products(%s)", (q,))


def test_search_hides_inactive_and_short_queries(api: psycopg.Connection) -> None:
    assert "8901000000006" not in codes(api, "select code from search_products('old paneer')")
    assert codes(api, "select code from search_products('p')") == []
    assert codes(api, "select code from search_products(%s)", ["paneer " * 50]) == []  # capped


def test_search_ranks_complete_labels_first_among_equals(api: psycopg.Connection) -> None:
    found = codes(api, "select code from search_products('paneer', 50)")
    assert found.index("8901000000007") > found.index("8901000000003")


# --------------------------------------------------------------------------- Data Health


def test_shelf_health_counts_live_products(api: psycopg.Connection) -> None:
    row = api.execute(
        "select products, incomplete, incomplete_pct, unverified from shelf_health"
        " where category = 'Paneer'"
    ).fetchone()
    assert (
        row == (7, 1, Decimal("14.3"), 1)
    )  # 7 live packs incl. the 500 g one  # 6 active; 1 incomplete; 1 complete with an unknown input


def test_anon_sees_reject_counts_but_never_payloads(api: psycopg.Connection) -> None:
    counts = dict(api.execute("select reason, rows_rejected from reject_reason_counts").fetchall())
    assert counts == {"macro_out_of_range": 2, "kcal_out_of_range": 1}
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        api.execute("select payload from rejected_records")


@pytest.mark.parametrize("view", ["shelf_health", "reject_reason_counts"])
def test_anon_may_only_read_the_api_views(api: psycopg.Connection, view: str) -> None:
    """SELECT only: no INSERT/UPDATE/DELETE/TRUNCATE grant on any API view."""
    privs = api.execute(
        "select p from unnest(array['SELECT','INSERT','UPDATE','DELETE','TRUNCATE']) p"
        " where has_table_privilege('anon', %s, p)",
        [f"public.{view}"],
    ).fetchall()
    assert privs == [("SELECT",)]
