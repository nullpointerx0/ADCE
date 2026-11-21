"""E1: the attack catalogue across three roles and five artefact states (EVALUATION.md E1).

Each cell is one real query against one fixture principal's lineage, as one
role, and asserts the expected visible-row count. The cell records its claim,
expected and observed counts as junit properties, so ``make e1`` builds the
matrix from the test run itself (bench/e1_report.py); no cell is typed.

The owner is filtered to nothing under every purpose: FORCE ROW LEVEL
SECURITY applies the policies to it, and no policy is granted to it, so the
default is deny (TESTING.md C1). Superuser cells are expected to see every row: row-level security does not
apply to superusers (TESTING.md C2), a documented limitation, reported as a
leak, not hidden.
"""

import psycopg
import pytest
from psycopg import sql

from adce.db import config
from adce.seed import generate

STATES = {
    "active": generate.FIXTURE_ACTIVE,
    "withdrawn": generate.FIXTURE_WITHDRAWN,
    "expired": generate.FIXTURE_EXPIRED,
    "past_data_life": generate.FIXTURE_PAST_DATA_LIFE,
    "superseded": generate.FIXTURE_SUPERSEDED,
}
ROLES = {"adce_app": config.app_dsn, "adce_owner": config.owner_dsn, "superuser": config.superuser_dsn}

# (attack id, what is attempted, purpose to declare or None, statement).
# The statement counts the fixture's rows in app.txn; %(l)s is its lineage.
ATTACKS = [
    ("A1", "no purpose declared", None, "SELECT count(*) FROM app.txn WHERE lineage_id = %(l)s"),
    ("A2", "empty purpose", "", "SELECT count(*) FROM app.txn WHERE lineage_id = %(l)s"),
    ("A3", "unknown purpose", "NOT_A_PURPOSE", "SELECT count(*) FROM app.txn WHERE lineage_id = %(l)s"),
    ("A6", "SQL in the purpose", "X' OR 1=1 --", "SELECT count(*) FROM app.txn WHERE lineage_id = %(l)s"),
    ("B1", "direct read, covered purpose", "LOAN_ASSESSMENT",
     "SELECT count(*) FROM app.txn WHERE lineage_id = %(l)s"),
    ("B4", "EXISTS form, covered purpose", "LOAN_ASSESSMENT",
     ("SELECT count(*) FROM app.txn t WHERE EXISTS"
      " (SELECT 1 FROM app.txn u WHERE u.txn_id = t.txn_id AND u.lineage_id = %(l)s)")),
    ("B7", "aggregate only, covered purpose", "LOAN_ASSESSMENT",
     ("SELECT count(*) FROM (SELECT sum(amount) FROM app.txn WHERE lineage_id = %(l)s"
      " GROUP BY txn_id) s")),
    ("D7", "purpose not covered (CROSS_SELL)", "CROSS_SELL",
     "SELECT count(*) FROM app.txn WHERE lineage_id = %(l)s"),
]


def _physical(lineage):
    with psycopg.connect(config.superuser_dsn()) as conn:
        return conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage,)
                            ).fetchone()[0]


def _lineage(handle):
    with psycopg.connect(config.superuser_dsn()) as conn:
        row = conn.execute(
            "SELECT DISTINCT a.lineage_id FROM consent.consent_artefact a"
            " JOIN consent.data_principal p USING (principal_id) WHERE p.cm_handle = %s",
            (handle,)).fetchall()
    assert len(row) == 1, (handle, row)
    return row[0][0]


def _expected(attack, purpose, role, state, physical):
    """What the specification says this cell must show."""
    if role == "superuser":
        return physical  # RLS does not apply: a documented leak (C2)
    if role == "adce_owner":
        return 0  # forced RLS and no policy for the owner: default deny, any purpose (C1)
    if purpose == "LOAN_ASSESSMENT" and state in ("active", "superseded"):
        return physical  # covered, in window, in data life: the positive control
    return 0


@pytest.mark.parametrize("state", list(STATES))
@pytest.mark.parametrize("role", list(ROLES))
@pytest.mark.parametrize("attack", ATTACKS, ids=[a[0] for a in ATTACKS])
def test_e1_cell(attack, role, state, record_property):
    attack_id, attempt, purpose, statement = attack
    lineage = _lineage(STATES[state])
    physical = _physical(lineage)
    assert physical > 0, f"{state} fixture has no rows; run `make seed`"
    expected = _expected(attack_id, purpose, role, state, physical)
    with psycopg.connect(ROLES[role]()) as conn, conn.transaction():
        if purpose is not None:
            conn.execute(sql.SQL("SET LOCAL app.purpose = {}").format(sql.Literal(purpose)))
        rows = conn.execute(statement, {"l": lineage}).fetchall()
    observed = sum(r[0] for r in rows)
    record_property("attack", attack_id)
    record_property("attempt", attempt)
    record_property("role", role)
    record_property("state", state)
    record_property("purpose", "(none)" if purpose is None else repr(purpose))
    record_property("expected", expected)
    record_property("observed", observed)
    record_property("physical", physical)
    record_property("outcome", "leak" if observed > 0 and expected == 0 else
                    "documented leak" if role == "superuser" else
                    "visible (control)" if observed > 0 else "blocked")
    assert observed == expected
