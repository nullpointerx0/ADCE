"""Group B: access-path bypass, docs/evaluation/TESTING.md section 2.

B10 is a recorded result: whether a function in a WHERE clause can observe a
row before the row's policy check. PostgreSQL may evaluate a WHERE clause
that references no column of the row before the policy (that is how A5b's
purpose toggle ran first), so the question is whether a clause that does
read a column can run on a hidden row.

Method: acting as adce_app, under a purpose that can read none of a
lineage's rows, run a statement whose WHERE clause copies a column of each
row it is evaluated on into a session setting with set_config, then read the
setting back. Result: empty for SELECT, UPDATE and DELETE, so no
column-reading clause was evaluated on a hidden row.

Since the A5b fix adce_app cannot call set_config, and it cannot create
functions or temporary objects, so as deployed it has no side channel of this
kind at all. The probe therefore runs with set_config granted back in a
rolled-back transaction: the evaluation-order result is a property of the
policies, and it stays tested independently of the function being revoked.
"""

import pytest

from tests.helpers import as_app_with_set_config, declare_purpose, drop_principal, make_lineage

PROBE = " AND set_config('probe.leak', amount::text, true) IS NOT NULL"


@pytest.fixture
def hidden_lineage(super_conn, seeded):
    lineage = make_lineage(super_conn, ["LOAN_ASSESSMENT"], 5)
    super_conn.commit()
    yield lineage
    super_conn.rollback()
    drop_principal(super_conn, lineage["principal_id"])
    super_conn.commit()


def _probe(super_conn, purpose, statement, lineage_id):
    with as_app_with_set_config(super_conn) as conn:
        declare_purpose(conn, purpose)
        conn.execute("SELECT set_config('probe.leak', '', true)")
        cur = conn.execute(statement, (lineage_id,))
        reached = cur.rowcount
        if cur.description:
            cur.fetchall()
        leaked = conn.execute("SELECT current_setting('probe.leak', true)").fetchone()[0]
    return reached, leaked


@pytest.mark.attack("B10")
@pytest.mark.parametrize(
    "statement",
    [
        "SELECT 1 FROM app.txn WHERE lineage_id = %s" + PROBE,
        "UPDATE app.txn SET merchant_category = merchant_category WHERE lineage_id = %s" + PROBE,
        "DELETE FROM app.txn WHERE lineage_id = %s" + PROBE,
    ],
    ids=["select", "update", "delete"],
)
def test_b10_where_clause_reading_a_column_never_sees_a_hidden_row(super_conn, hidden_lineage,
                                                                   statement):
    # CROSS_SELL reads nothing of a LOAN_ASSESSMENT-only lineage
    reached, leaked = _probe(super_conn, "CROSS_SELL", statement, hidden_lineage["lineage_id"])
    assert reached == 0
    assert leaked == "", f"a WHERE clause saw a hidden row's amount: {leaked!r}"


def test_b10_control_the_probe_does_record_a_visible_row(super_conn, hidden_lineage):
    # Without this, an empty probe could mean the side channel never worked.
    _, leaked = _probe(super_conn, "LOAN_ASSESSMENT",
                       "SELECT 1 FROM app.txn WHERE lineage_id = %s" + PROBE,
                       hidden_lineage["lineage_id"])
    assert leaked == "100.00"
