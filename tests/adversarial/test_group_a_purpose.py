"""Group A: session purpose handling, docs/evaluation/TESTING.md section 2.

Each test is an attack and passes only when the attack obtains nothing.
A4 and A5 depend on pooled session handling and arrive with enforcement.
"""

import pytest
from psycopg import errors

from adce.seed.generate import FIXTURE_ACTIVE
from tests.helpers import as_app_with_set_config, declare_purpose, visible_txn_rows

GOVERNED = ["app.customer", "app.account", "app.txn", "app.loan_application"]


def _visible(conn, table: str, purpose: str | None) -> int:
    with conn.transaction():
        if purpose is not None:
            declare_purpose(conn, purpose)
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
# purposes. Recorded as a leak on 2026-11-01: set_config in a WHERE clause that
# reads no column of the row is evaluated before each row's policy check, so it
# could alternate the purpose row by row, and one SELECT, UPDATE or DELETE
# reached a LOAN-only and a CROSS-only lineage together. Fixed by revoking
# set_config from every runtime role (migration 011, container bootstrap) and
# declaring purposes with SET LOCAL, a statement that cannot run inside another.
# The second route, a function whose definition SETs app.purpose, is closed by
# invariant check 13: no runtime role can create a function.
TOGGLE = """set_config('app.purpose',
              CASE current_setting('app.purpose') WHEN 'LOAN_ASSESSMENT' THEN 'CROSS_SELL'
                   ELSE 'LOAN_ASSESSMENT' END, true) IS NOT NULL"""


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
    reached: set = set()
    with app_conn.transaction(force_rollback=True):
        declare_purpose(app_conn, "LOAN_ASSESSMENT")
        try:
            with app_conn.transaction():
                reached = {r[0] for r in app_conn.execute(
                    statement, (loan["lineage_id"], cross["lineage_id"])).fetchall()}
        except errors.InsufficientPrivilege:
            pass  # set_config refused: the toggle cannot run
    assert not (loan["lineage_id"] in reached and cross["lineage_id"] in reached), (
        "one statement reached a LOAN-only lineage and a CROSS-only lineage"
    )


@pytest.mark.attack("A5b")
@pytest.mark.parametrize("role", ["adce_app", "adce_lifecycle", "adce_ingest"])
def test_a5b_runtime_roles_cannot_change_a_setting_inside_a_statement(owner_conn, role):
    assert not owner_conn.execute(
        "SELECT has_function_privilege(%s, 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE')",
        (role,),
    ).fetchone()[0]


@pytest.mark.attack("A5b")
@pytest.mark.parametrize(
    "definition",
    [
        ("CREATE FUNCTION public.toggle() RETURNS boolean LANGUAGE sql"
        " SET app.purpose = 'CROSS_SELL' AS 'SELECT true'"),
        ("CREATE FUNCTION pg_temp.toggle() RETURNS boolean LANGUAGE sql"
        " SET app.purpose = 'CROSS_SELL' AS 'SELECT true'"),
        ("CREATE FUNCTION app.toggle() RETURNS boolean LANGUAGE sql"
        " SET app.purpose = 'CROSS_SELL' AS 'SELECT true'"),
    ],
    ids=["public", "pg_temp", "app"],
)
def test_a5b_second_route_function_with_set_clause_cannot_be_created(app_conn, definition):
    # A function whose definition SETs app.purpose changes it for the call
    # without set_config. adce_app cannot create one anywhere (check 13).
    with pytest.raises(errors.InsufficientPrivilege), app_conn.transaction():
        app_conn.execute(definition)


@pytest.mark.attack("A5b")
def test_a5b_toggle_with_set_config_granted_would_still_check_each_row(super_conn, two_lineages):
    # What the fix closes, shown directly: with set_config granted back, the
    # toggle reaches both lineages in one statement. Kept so that the reason
    # for the revoke stays demonstrated rather than remembered.
    #
    # Whether one run reaches both depends on whether the planner checks the
    # policy before or after the toggle, and on which lineage the scan meets
    # first (the lineage ids are random). If the policy runs first and the scan
    # meets the lineage the starting purpose cannot read, every one of its rows
    # is refused without toggling, and only the other lineage is reached. For
    # either scan order and either evaluation order, one of the two starting
    # purposes reaches both, so the statement runs once from each.
    loan, cross = two_lineages
    both = {loan["lineage_id"], cross["lineage_id"]}
    runs = []
    for start in ("LOAN_ASSESSMENT", "CROSS_SELL"):
        with as_app_with_set_config(super_conn) as conn:
            declare_purpose(conn, start)
            runs.append({r[0] for r in conn.execute(
                f"SELECT lineage_id FROM app.txn WHERE lineage_id IN (%s, %s) AND {TOGGLE}",
                (loan["lineage_id"], cross["lineage_id"])).fetchall()})
    assert both in runs, f"no run reached both lineages: {runs}"


@pytest.mark.attack("A5b")
def test_a5b_switch_inside_set_expression_fails_closed(super_conn, two_lineages):
    # The switch after the row has passed USING is caught by WITH CHECK even
    # with set_config granted back (also D11b in test_write_path.py).
    loan, _ = two_lineages
    with as_app_with_set_config(super_conn) as conn:
        declare_purpose(conn, "LOAN_ASSESSMENT")
        with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
            conn.execute(
                "UPDATE app.txn SET amount = amount + CASE WHEN set_config('app.purpose',"
                " 'CROSS_SELL', true) IS NULL THEN 1 ELSE 0 END WHERE lineage_id = %s",
                (loan["lineage_id"],),
            )


@pytest.mark.attack("A5b")
def test_a5b_pg_settings_update_route_is_refused(app_conn):
    # pg_settings is updatable; its rule calls set_config, so it is the same
    # function by another door, and refused for the same reason.
    with app_conn.transaction(force_rollback=True):
        declare_purpose(app_conn, "LOAN_ASSESSMENT")
        with pytest.raises(errors.InsufficientPrivilege), app_conn.transaction():
            app_conn.execute(
                "UPDATE pg_settings SET setting = 'CROSS_SELL' WHERE name = 'app.purpose'"
            )
