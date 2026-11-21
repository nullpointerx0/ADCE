import pytest

from adce.compiler.install import MissingCategory, install

POLICIES = "SELECT polrelid::regclass::text, polname, oid FROM pg_policy ORDER BY 1, 2"


def test_install_refuses_a_governed_table_with_no_category(owner_conn):
    # Fails closed before touching any policy: a table without its category
    # conjunct would be more permissive than the specification (FIXES.md item 5).
    before = owner_conn.execute(POLICIES).fetchall()
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute(
            "DELETE FROM consent.table_category WHERE schema_name = 'app' AND table_name = 'txn'"
        )
        with pytest.raises(MissingCategory, match="app.txn"):
            install(owner_conn)
        assert owner_conn.execute(POLICIES).fetchall() == before


def test_reinstalling_the_rendered_policies_proves_them_again(owner_conn):
    # The same rendered text, so the shared database ends as it began, apart
    # from one more FAITHFUL record per policy.
    owner_conn.rollback()
    before = owner_conn.execute("SELECT count(*) FROM consent.policy_version").fetchone()[0]
    installed = install(owner_conn)
    assert len(installed) == 4
    added = owner_conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE v.outcome = 'FAITHFUL' AND p.installed)"
        " FROM consent.policy_version p JOIN consent.verification_result v USING (policy_id)"
        " WHERE p.policy_id > (SELECT max(policy_id) - 28 FROM consent.policy_version)").fetchone()
    assert added == (28, 28)
    assert owner_conn.execute("SELECT count(*) FROM consent.policy_version").fetchone()[0] == before + 28
