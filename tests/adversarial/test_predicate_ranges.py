"""Every column the predicate computes with has a bounded, finite range.

The predicate runs per row, so a value that makes it raise an error does not
reject one document or one write: it takes out every read of the table that
reaches the row. And a non-finite time silently satisfies a comparison that
was meant to expire (``'infinity' + interval > t`` is true for every t).
Migration 015; the class is recorded in docs/SIGNING.md section 6a item 8.

That every governed table carries the bound is checked with the other proof
assumptions, in test_policy_source.py.

Each attack runs as adce_app inside a superuser transaction that is rolled
back, so it needs no committed fixtures and leaves nothing behind.

Since migration 018 adce_app cannot supply collected_at at all; the column
default always applies. The range constraint still guards every role that can
write the column (the seed, and any future loader), so the reproductions
grant the column back to adce_app inside their rolled-back transaction, as a
stand-in for such a role.
"""

import pytest
from psycopg import errors

from tests.helpers import declare_purpose, make_lineage, supersede

# Within range of every bound below, and ten years from the timestamptz
# maximum (294276 AD), so the predicate's sum stays in range at the 3650 days
# make_lineage gives an artefact and leaves it at 36500.
NEAR_MAXIMUM = "294266-01-01 00:00:00+00"
INSERT_TXN = """
    INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,
                         artefact_id, lineage_id, collected_at)
    VALUES (%s, 10.00, now(), 'FUEL', %s, %s, %s)
"""


def _lineage(conn):
    lineage = make_lineage(conn, ["LOAN_ASSESSMENT"])
    lineage["account_id"] = conn.execute(
        "SELECT account_id FROM app.txn WHERE txn_id = %s", (lineage["txn_ids"][0],)
    ).fetchone()[0]
    return lineage


def _insert_as_app(conn, lineage, collected_at):
    # As a role that may write collected_at; adce_app as deployed may not.
    conn.execute("GRANT INSERT (collected_at) ON app.txn TO adce_app")
    conn.execute("SET LOCAL ROLE adce_app")
    declare_purpose(conn, "LOAN_ASSESSMENT")
    conn.execute(INSERT_TXN, (lineage["account_id"], lineage["artefact_id"],
                              lineage["lineage_id"], collected_at))
    conn.execute("RESET ROLE")


@pytest.mark.parametrize("collected_at", ["infinity", NEAR_MAXIMUM, "2036-01-01 00:00:00+00",
                                          "2020-01-01 00:00:00+00"])
def test_app_cannot_supply_collected_at_at_all(super_conn, collected_at):
    # Migration 018. A future value inside the range would keep a row inside
    # its data life for as long as the application liked. INSERT ... SELECT
    # ... WHERE false reaches no row, so no policy is evaluated: a 42501 here
    # can only be the missing column privilege, whatever the value.
    with super_conn.transaction(force_rollback=True):
        lineage = _lineage(super_conn)
        super_conn.execute("SET LOCAL ROLE adce_app")
        declare_purpose(super_conn, "LOAN_ASSESSMENT")
        with pytest.raises(errors.InsufficientPrivilege), super_conn.transaction():
            super_conn.execute(
                "INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,"
                " artefact_id, lineage_id, collected_at)"
                " SELECT %s, 10.00, now(), 'FUEL', %s, %s, %s WHERE false",
                (lineage["account_id"], lineage["artefact_id"], lineage["lineage_id"],
                 collected_at))


def test_app_rows_take_collected_at_from_the_default(super_conn):
    # Non-vacuity: adce_app can still insert, and the row's collected_at is
    # the inserting transaction's time.
    with super_conn.transaction(force_rollback=True):
        lineage = _lineage(super_conn)
        super_conn.execute("SET LOCAL ROLE adce_app")
        declare_purpose(super_conn, "LOAN_ASSESSMENT")
        txn_id = super_conn.execute(
            "INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,"
            " artefact_id, lineage_id) VALUES (%s, 10.00, now(), 'FUEL', %s, %s)"
            " RETURNING txn_id",
            (lineage["account_id"], lineage["artefact_id"], lineage["lineage_id"]),
        ).fetchone()[0]
        super_conn.execute("RESET ROLE")
        assert super_conn.execute(
            "SELECT collected_at = now() FROM app.txn WHERE txn_id = %s", (txn_id,)
        ).fetchone()[0]


@pytest.mark.parametrize("collected_at", ["infinity", NEAR_MAXIMUM])
def test_a_role_that_may_write_collected_at_is_still_held_to_the_range(super_conn, collected_at):
    # Both pass the policy's WITH CHECK; only the constraint refuses them.
    with super_conn.transaction(force_rollback=True):
        lineage = _lineage(super_conn)
        with pytest.raises(errors.CheckViolation), super_conn.transaction():
            _insert_as_app(super_conn, lineage, collected_at)


@pytest.mark.parametrize("collected_at", ["infinity", "-infinity", NEAR_MAXIMUM])
def test_the_constraint_refuses_a_collected_at_outside_the_range(super_conn, collected_at):
    # As the superuser, which bypasses RLS: '-infinity' is already refused by
    # the WITH CHECK (its data life is over), so only here does it reach the
    # constraint, which must hold for rows written by any role.
    with super_conn.transaction(force_rollback=True):
        lineage = _lineage(super_conn)
        with pytest.raises(errors.CheckViolation), super_conn.transaction():
            super_conn.execute(INSERT_TXN, (lineage["account_id"], lineage["artefact_id"],
                                            lineage["lineage_id"], collected_at))


def test_without_the_bound_one_row_takes_out_the_read_path(super_conn):
    # The attack the bound closes, reproduced with the constraint dropped: a row
    # inserted while the artefact's data life is short enough for the sum to
    # stay in range, then a validly superseding artefact at the maximum data
    # life. Every read of the table now raises instead of returning rows.
    with super_conn.transaction(force_rollback=True):
        super_conn.execute("ALTER TABLE app.txn DROP CONSTRAINT txn_collected_at_range")
        lineage = _lineage(super_conn)
        _insert_as_app(super_conn, lineage, NEAR_MAXIMUM)
        successor = supersede(super_conn, lineage, lineage["artefact_id"], ["LOAN_ASSESSMENT"])
        super_conn.execute(
            "UPDATE consent.consent_artefact SET data_life_days = 36500 WHERE artefact_id = %s",
            (successor,),
        )
        super_conn.execute("SET LOCAL ROLE adce_app")
        declare_purpose(super_conn, "LOAN_ASSESSMENT")
        with pytest.raises(errors.DatetimeFieldOverflow), super_conn.transaction():
            super_conn.execute("SELECT count(*) FROM app.txn").fetchone()


def test_without_the_bound_an_infinite_row_never_leaves_its_data_life(super_conn):
    with super_conn.transaction(force_rollback=True):
        super_conn.execute("ALTER TABLE app.txn DROP CONSTRAINT txn_collected_at_range")
        lineage = _lineage(super_conn)
        _insert_as_app(super_conn, lineage, "infinity")
        super_conn.execute(
            "UPDATE consent.consent_artefact SET data_life_days = 1 WHERE artefact_id = %s",
            (lineage["artefact_id"],),
        )
        super_conn.execute("SET LOCAL ROLE adce_app")
        declare_purpose(super_conn, "LOAN_ASSESSMENT")
        visible = super_conn.execute(
            "SELECT count(*) FROM app.txn WHERE lineage_id = %s AND collected_at = 'infinity'",
            (lineage["lineage_id"],),
        ).fetchone()[0]
        assert visible == 1


def test_the_largest_allowed_collected_at_stays_in_range_at_the_longest_data_life(super_conn):
    # The bound is safe only if bound + 36500 days is a timestamptz. Compared in
    # SQL: psycopg cannot load a time after year 9999, which is also why the
    # bound is 10000-01-01 rather than something nearer the timestamptz maximum.
    assert super_conn.execute(
        "SELECT '9999-12-31 23:59:59.999999+00'::timestamptz + interval '36500 days'"
        " > '10000-01-01 00:00:00+00'"
    ).fetchone()[0]


@pytest.mark.parametrize("column, value", [
    ("consent_start", "-infinity"),
    ("consent_expiry", "infinity"),
])
def test_artefact_window_must_be_finite(super_conn, column, value):
    with super_conn.transaction(force_rollback=True):
        lineage = make_lineage(super_conn, ["LOAN_ASSESSMENT"])
        with pytest.raises(errors.CheckViolation), super_conn.transaction():
            super_conn.execute(
                f"UPDATE consent.consent_artefact SET {column} = %s WHERE artefact_id = %s",
                (value, lineage["artefact_id"]),
            )


@pytest.mark.parametrize("column, value", [
    ("key_valid_from", "-infinity"),
    ("key_valid_to", "infinity"),
])
def test_key_window_must_be_finite(super_conn, column, value):
    # psycopg cannot load an infinite timestamptz into a datetime, so one such
    # registry row would make verification fail with an error for every
    # document from that Consent Manager.
    with super_conn.transaction(force_rollback=True), pytest.raises(errors.CheckViolation):
        super_conn.execute(f"UPDATE consent.consent_manager SET {column} = %s", (value,))

