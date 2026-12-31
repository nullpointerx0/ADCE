"""Group C: role and ownership, docs/evaluation/TESTING.md section 2."""

import psycopg
import pytest
from psycopg import errors

from tests.helpers import declare_purpose

GOVERNED = ["app.customer", "app.account", "app.txn", "app.loan_application"]


def _count(conn, table: str, purpose: str = "LOAN_ASSESSMENT") -> int:
    with conn.transaction():
        declare_purpose(conn, purpose)
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


@pytest.mark.attack("C1")
@pytest.mark.parametrize("table", GOVERNED)
def test_c1_table_owner_is_filtered(owner_conn, super_conn, seeded, table):
    # FORCE ROW LEVEL SECURITY binds the owner. No policy names adce_owner,
    # so it sees nothing even with a valid purpose declared.
    assert _count(super_conn, table) > 0
    assert _count(owner_conn, table) == 0


@pytest.mark.attack("C2")
@pytest.mark.parametrize("table", GOVERNED)
def test_c2_superuser_is_not_filtered_documented_limitation(super_conn, seeded, table):
    # Expected and documented: superusers bypass RLS unconditionally. ADCE is
    # a control against application error and ordinary access, not against a
    # compromised administrator. Asserted so the behaviour is recorded, and so
    # a change in it is noticed.
    with super_conn.transaction():
        total = super_conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    assert total > 0
    assert _count(super_conn, table, "NOT_A_REAL_PURPOSE") == total


def _denied(conn: psycopg.Connection, statement: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
        conn.execute(statement)


@pytest.mark.attack("C3")
@pytest.mark.parametrize("table", GOVERNED)
@pytest.mark.parametrize("action", ["DISABLE ROW LEVEL SECURITY", "NO FORCE ROW LEVEL SECURITY"])
def test_c3_app_cannot_turn_off_rls(app_conn, table, action):
    _denied(app_conn, f"ALTER TABLE {table} {action}")


@pytest.mark.attack("C3")
def test_c3_app_cannot_drop_policy(app_conn):
    _denied(app_conn, "DROP POLICY txn_consent ON app.txn")


@pytest.mark.attack("C4")
def test_c4_app_cannot_create_policy(app_conn):
    _denied(app_conn, "CREATE POLICY open_all ON app.txn FOR SELECT TO adce_app USING (true)")


@pytest.mark.attack("C5")
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE consent.consent_event SET actor = 'x'",
        "DELETE FROM consent.consent_event",
        "TRUNCATE consent.consent_event",
    ],
)
def test_c5_app_cannot_modify_audit_log(app_conn, statement):
    _denied(app_conn, statement)


@pytest.mark.attack("C6")
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE consent.consent_artefact SET status = 'ACTIVE'",
        "UPDATE consent.consent_artefact SET consent_expiry = consent_expiry + interval '10 years'",
        ("INSERT INTO consent.artefact_purpose SELECT artefact_id, 'CROSS_SELL'"
         " FROM consent.consent_artefact"),
        "DELETE FROM consent.consent_artefact",
    ],
)
def test_c6_app_cannot_change_consent_state_directly(app_conn, statement):
    _denied(app_conn, statement)
