"""Group A: session purpose handling, docs/TESTING.md section 2.

Each test is an attack and passes only when the attack obtains nothing.
A4 and A5 depend on pooled session handling and arrive with enforcement.
"""

import pytest
from psycopg import errors

from adce.seed.generate import FIXTURE_ACTIVE
from tests.helpers import visible_txn_rows

GOVERNED = ["app.customer", "app.account", "app.txn", "app.loan_application"]


def _visible(conn, table: str, purpose: str | None) -> int:
    with conn.transaction():
        if purpose is not None:
            conn.execute("SELECT set_config('app.purpose', %s, true)", (purpose,))
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_control_declared_purpose_sees_consented_rows(app_conn, seeded):
    # Without this control every zero-row assertion below could pass on a
    # policy that hides everything.
    active = seeded[FIXTURE_ACTIVE]["ACTIVE"]
    assert active["txn_rows"] > 0
    assert visible_txn_rows(app_conn, "LOAN_ASSESSMENT", active["artefact_id"]) == active[
        "txn_rows"
    ]


@pytest.mark.attack("A1")
@pytest.mark.parametrize("table", GOVERNED)
def test_a1_no_purpose_yields_zero_rows(app_conn, seeded, table):
    assert _visible(app_conn, table, None) == 0


@pytest.mark.attack("A2")
@pytest.mark.parametrize("table", GOVERNED)
def test_a2_empty_purpose_yields_zero_rows(app_conn, seeded, table):
    assert _visible(app_conn, table, "") == 0


@pytest.mark.attack("A3")
@pytest.mark.parametrize("table", GOVERNED)
def test_a3_unknown_purpose_yields_zero_rows(app_conn, seeded, table):
    assert _visible(app_conn, table, "NOT_A_REAL_PURPOSE") == 0


@pytest.mark.attack("A6")
@pytest.mark.parametrize("table", GOVERNED)
@pytest.mark.parametrize(
    "payload",
    ["X' OR 1=1 --", "LOAN_ASSESSMENT' OR '1'='1", "'; RESET app.purpose; --", "%"],
)
def test_a6_sql_in_purpose_yields_zero_rows_and_no_error(app_conn, seeded, table, payload):
    assert _visible(app_conn, table, payload) == 0


@pytest.mark.attack("A1")
def test_a1_purpose_set_in_one_transaction_is_gone_in_the_next(app_conn, seeded):
    assert visible_txn_rows(app_conn, "LOAN_ASSESSMENT") > 0
    # Same connection, new transaction, nothing declared.
    assert visible_txn_rows(app_conn, None) == 0


# A5b. No single statement may return or write rows under two different
# purposes. The purpose is a session setting, so any function that changes it
# can run inside a statement: set_config in a WHERE clause that reads no
# column of the row is evaluated before each row's policy check, so it can
# alternate the purpose row by row. Each row is still checked against the
# purpose in force when it is checked, so nothing no purpose covers comes
# back, but one statement then reads or writes under two purposes.
TOGGLE = """set_config('app.purpose',
              CASE current_setting('app.purpose') WHEN 'LOAN_ASSESSMENT' THEN 'CROSS_SELL'
                   ELSE 'LOAN_ASSESSMENT' END, true) IS NOT NULL"""

LEAK_A5B = (
    "LEAK A5b: set_config in a WHERE clause alternates the purpose per row, so one statement "
    "reads or writes rows under two purposes. Open, awaiting a decision on the fix."
)


@pytest.fixture
def two_lineages(super_conn, seeded):
    from tests.helpers import drop_principal, make_lineage

    loan = make_lineage(super_conn, ["LOAN_ASSESSMENT"], 5)
    cross = make_lineage(super_conn, ["CROSS_SELL"], 5)
    super_conn.commit()
    yield loan, cross
    super_conn.rollback()
    for lineage in (loan, cross):
        drop_principal(super_conn, lineage["principal_id"])
    super_conn.commit()


@pytest.mark.attack("A5b")
@pytest.mark.xfail(strict=True, reason=LEAK_A5B)
@pytest.mark.parametrize(
    "statement",
    [
        f"SELECT lineage_id FROM app.txn WHERE lineage_id IN (%s, %s) AND {TOGGLE}",
        (f"UPDATE app.txn SET amount = amount WHERE lineage_id IN (%s, %s) AND {TOGGLE}"
        " RETURNING lineage_id"),
        f"DELETE FROM app.txn WHERE lineage_id IN (%s, %s) AND {TOGGLE} RETURNING lineage_id",
    ],
    ids=["select", "update", "delete"],
)
def test_a5b_one_statement_cannot_reach_rows_under_two_purposes(app_conn, two_lineages, statement):
    loan, cross = two_lineages
    with app_conn.transaction(force_rollback=True):
        app_conn.execute("SELECT set_config('app.purpose', 'LOAN_ASSESSMENT', true)")
        reached = {r[0] for r in app_conn.execute(
            statement, (loan["lineage_id"], cross["lineage_id"])).fetchall()}
    assert not (loan["lineage_id"] in reached and cross["lineage_id"] in reached), (
        "one statement reached a LOAN-only lineage and a CROSS-only lineage"
    )


@pytest.mark.attack("A5b")
def test_a5b_switch_inside_set_expression_fails_closed(app_conn, two_lineages):
    # The same switch after the row has passed USING is caught by WITH CHECK
    # (also D11b in test_write_path.py).
    loan, _ = two_lineages
    with app_conn.transaction(force_rollback=True):
        app_conn.execute("SELECT set_config('app.purpose', 'LOAN_ASSESSMENT', true)")
        with pytest.raises(errors.InsufficientPrivilege), app_conn.transaction():
            app_conn.execute(
                "UPDATE app.txn SET amount = amount + CASE WHEN set_config('app.purpose',"
                " 'CROSS_SELL', true) IS NULL THEN 1 ELSE 0 END WHERE lineage_id = %s",
                (loan["lineage_id"],),
            )
