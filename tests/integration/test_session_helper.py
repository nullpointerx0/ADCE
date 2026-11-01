"""The session helper against the real database."""

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from adce.db import config
from adce.db.session import pooled_purpose_session, purpose_session, purpose_transaction


def test_purpose_session_reads_consented_rows(seeded):
    with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
        assert conn.execute("SELECT current_setting('app.purpose')").fetchone()[0] == (
            "LOAN_ASSESSMENT"
        )
        assert conn.execute("SELECT count(*) FROM app.txn").fetchone()[0] > 0


def test_purpose_does_not_outlive_its_transaction(app_conn, seeded):
    with purpose_transaction(app_conn, "LOAN_ASSESSMENT"):
        assert app_conn.execute("SELECT count(*) FROM app.txn").fetchone()[0] > 0
    with app_conn.transaction():
        setting = app_conn.execute("SELECT current_setting('app.purpose', true)").fetchone()[0]
        assert setting in (None, "")
        assert app_conn.execute("SELECT count(*) FROM app.txn").fetchone()[0] == 0


def test_purpose_does_not_leak_to_next_pooled_request(seeded):
    # One connection, so the second request is guaranteed to reuse it.
    with ConnectionPool(config.app_dsn(), min_size=1, max_size=1, open=True) as pool:
        with pooled_purpose_session(pool, "LOAN_ASSESSMENT") as conn:
            first_pid = conn.info.backend_pid
            assert conn.execute("SELECT count(*) FROM app.txn").fetchone()[0] > 0
        with pool.connection() as conn:
            assert conn.info.backend_pid == first_pid
            assert conn.execute("SELECT count(*) FROM app.txn").fetchone()[0] == 0


def test_refuses_to_nest_inside_an_open_transaction(app_conn):
    # Nested, the purpose would be set on the outer transaction and outlive the block.
    app_conn.execute("SELECT 1")
    with pytest.raises(RuntimeError), purpose_transaction(app_conn, "LOAN_ASSESSMENT"):
        pass
    app_conn.rollback()


def test_refuses_autocommit_connection():
    with (
        psycopg.connect(config.app_dsn(), autocommit=True) as conn,
        pytest.raises(RuntimeError),
        purpose_transaction(conn, "LOAN_ASSESSMENT"),
    ):
        pass


# The purpose is written into a SET LOCAL statement because SET takes no bind
# parameters, so the quoting is an injection surface and is tested as one, with
# the helper's character-class check bypassed. psycopg sends a statement with
# no parameters over the simple query protocol, which runs several statements
# if it is given several: a quoting failure would execute the payload's second
# statement, and that statement would set the purpose to LOAN_ASSESSMENT.
INJECTIONS = [
    "X'; SET LOCAL app.purpose = 'LOAN_ASSESSMENT'; --",
    "X';\nSET LOCAL app.purpose = 'LOAN_ASSESSMENT';\n--",
    "X' -- \n; SET LOCAL app.purpose = 'LOAN_ASSESSMENT'",
    "X\\'; SET LOCAL app.purpose = 'LOAN_ASSESSMENT'; --",
    "X''; SET LOCAL app.purpose = 'LOAN_ASSESSMENT'; /*",
]


@pytest.mark.parametrize("payload", INJECTIONS)
def test_set_local_quoting_runs_no_second_statement(app_conn, seeded, payload):
    from adce.db.session import set_local_purpose

    with app_conn.transaction():
        set_local_purpose(app_conn, payload)
        setting = app_conn.execute("SELECT current_setting('app.purpose', true)").fetchone()[0]
        visible = app_conn.execute("SELECT count(*) FROM app.txn").fetchone()[0]
    # The whole payload became the purpose, literally; LOAN_ASSESSMENT was never set.
    assert setting == payload
    assert visible == 0
    with app_conn.transaction():
        after = app_conn.execute("SELECT current_setting('app.purpose', true)").fetchone()[0]
    assert after in (None, "")


def test_unknown_well_formed_purpose_is_declared_and_returns_nothing(seeded):
    # PRD FR3.4, through the helper: declarable, and zero rows.
    with purpose_session(config.app_dsn(), "NOT_A_REAL_PURPOSE") as conn:
        assert conn.execute("SELECT current_setting('app.purpose')").fetchone()[0] == (
            "NOT_A_REAL_PURPOSE"
        )
        assert conn.execute("SELECT count(*) FROM app.txn").fetchone()[0] == 0
