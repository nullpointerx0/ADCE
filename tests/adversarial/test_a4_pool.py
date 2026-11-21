"""A4: a purpose set with plain SET must not reach the next request on a pooled connection.

The control shows the leak is real on a pool without the reset hook; the
attack shows ``app_pool``'s DISCARD ALL removes it.
"""

import pytest
from psycopg_pool import ConnectionPool

from adce.db import config
from adce.db.session import app_pool

COUNT = "SELECT count(*) FROM app.txn"


def _misbehave_then_reuse(pool):
    with pool.connection() as conn:
        # The mistake: SET, not SET LOCAL, so it is a session setting.
        conn.execute("SET app.purpose = 'LOAN_ASSESSMENT'")
        conn.commit()
        first = conn.info.backend_pid
    with pool.connection() as conn:
        assert conn.info.backend_pid == first  # same connection, a new request
        return conn.execute(COUNT).fetchone()[0], conn.execute(
            "SELECT current_setting('app.purpose', true)").fetchone()[0]


def test_a4_control_plain_pool_leaks_a_session_purpose(seeded):
    with ConnectionPool(config.app_dsn(), min_size=1, max_size=1, open=True) as pool:
        rows, setting = _misbehave_then_reuse(pool)
    assert setting == "LOAN_ASSESSMENT" and rows > 0


@pytest.mark.attack("A4")
def test_a4_app_pool_discards_the_purpose_on_return(seeded):
    with app_pool(config.app_dsn(), min_size=1, max_size=1, open=True) as pool:
        rows, setting = _misbehave_then_reuse(pool)
    assert setting in (None, "") and rows == 0
