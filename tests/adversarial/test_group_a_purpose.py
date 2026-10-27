"""Group A: session purpose handling, docs/TESTING.md section 2.

Each test is an attack and passes only when the attack obtains nothing.
A4 and A5 depend on pooled session handling and arrive with enforcement.
"""

import pytest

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
