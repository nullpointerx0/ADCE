"""S1's harness alters the installed policies only inside a transaction that rolls back.

The experiment must never leave a per-statement clock installed: the installed policies are the
ones the verifier proved, and D7 stands.
"""

import psycopg

from adce.db import config
from bench import s1_statement_time as s1


def _counts(conn):
    return conn.execute(
        "SELECT count(*) FILTER (WHERE qual LIKE %s OR with_check LIKE %s),"
        " count(*) FILTER (WHERE qual LIKE %s OR with_check LIKE %s) FROM pg_policies",
        ("%clock_timestamp()%",) * 2 + ("%statement_timestamp()%",) * 2).fetchone()


def test_the_statement_arm_leaves_the_installed_policies_unchanged(tmp_path):
    with psycopg.connect(config.superuser_dsn()) as conn:
        before = _counts(conn)
    result = s1.run_arm("statement", 1, 0, tmp_path)
    with psycopg.connect(config.superuser_dsn()) as conn:
        after = _counts(conn)
    assert result["policies_reading_statement_timestamp"] == before[0]   # the arm did alter them all, in its transaction
    assert before == after and after[1] == 0                         # and nothing was left behind
    assert after[0] == before[0] and before[0] >= 28


def test_the_experiment_does_not_change_the_default_clock():
    from adce.compiler import semantics

    assert semantics.NOW == "clock_timestamp()"
