"""Group B: access-path bypass, docs/TESTING.md section 2.

B10 is a recorded result: whether a function in a WHERE clause can observe a
row before the row's policy check. PostgreSQL may evaluate a WHERE clause
that references no column of the row before the policy (that is how A5b's
purpose toggle runs first), so the question is whether a clause that does
read a column can run on a hidden row.

Method: as adce_app, under a purpose that can read none of a lineage's rows,
run a statement whose WHERE clause copies a column of each row it is
evaluated on into a session setting (set_config is the only side channel
adce_app has: it cannot create functions or temporary objects). Then read
the setting back. Result: empty for SELECT, UPDATE and DELETE, so no
column-reading clause was evaluated on a hidden row.
"""

import pytest

from tests.helpers import drop_principal, make_lineage


@pytest.fixture
def hidden_lineage(super_conn, seeded):
    lineage = make_lineage(super_conn, ["LOAN_ASSESSMENT"], 5)
    super_conn.commit()
    yield lineage
    super_conn.rollback()
    drop_principal(super_conn, lineage["principal_id"])
    super_conn.commit()


@pytest.mark.attack("B10")
@pytest.mark.parametrize(
    "statement",
    [
        ("SELECT 1 FROM app.txn WHERE lineage_id = %s"
        " AND set_config('probe.leak', amount::text, true) IS NOT NULL"),
        ("UPDATE app.txn SET merchant_category = merchant_category WHERE lineage_id = %s"
        " AND set_config('probe.leak', amount::text, true) IS NOT NULL"),
        ("DELETE FROM app.txn WHERE lineage_id = %s"
        " AND set_config('probe.leak', amount::text, true) IS NOT NULL"),
    ],
    ids=["select", "update", "delete"],
)
def test_b10_where_clause_reading_a_column_never_sees_a_hidden_row(app_conn, hidden_lineage,
                                                                   statement):
    with app_conn.transaction(force_rollback=True):
        # CROSS_SELL reads nothing of a LOAN_ASSESSMENT-only lineage
        app_conn.execute("SELECT set_config('app.purpose', 'CROSS_SELL', true)")
        app_conn.execute("SELECT set_config('probe.leak', '', true)")
        reached = app_conn.execute(statement, (hidden_lineage["lineage_id"],)).rowcount
        leaked = app_conn.execute("SELECT current_setting('probe.leak', true)").fetchone()[0]
    assert reached == 0
    assert leaked == "", f"a WHERE clause saw a hidden row's amount: {leaked!r}"


def test_b10_control_the_probe_does_record_a_visible_row(app_conn, hidden_lineage):
    # Without this, an empty probe could mean the side channel never worked.
    with app_conn.transaction(force_rollback=True):
        app_conn.execute("SELECT set_config('app.purpose', 'LOAN_ASSESSMENT', true)")
        app_conn.execute("SELECT set_config('probe.leak', '', true)")
        app_conn.execute(
            "SELECT 1 FROM app.txn WHERE lineage_id = %s"
            " AND set_config('probe.leak', amount::text, true) IS NOT NULL",
            (hidden_lineage["lineage_id"],),
        ).fetchall()
        assert app_conn.execute("SELECT current_setting('probe.leak', true)").fetchone()[0] == "100.00"
