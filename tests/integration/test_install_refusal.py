import logging

import pytest

from adce.compiler.install import MissingCategory, UnverifiedPolicy, install

POLICIES = "SELECT polrelid::regclass::text, polname, oid FROM pg_policy ORDER BY 1, 2"


def test_install_refuses_a_governed_table_with_no_category(owner_conn):
    # Fails closed before verification and before touching any policy: a
    # table without its category conjunct would be more permissive than the
    # specification (FIXES.md item 5).
    before = owner_conn.execute(POLICIES).fetchall()
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute(
            "DELETE FROM consent.table_category WHERE schema_name = 'app' AND table_name = 'txn'"
        )
        with pytest.raises(MissingCategory, match="app.txn"):
            install(owner_conn, allow_unverified_pre_m6=False)
        assert owner_conn.execute(POLICIES).fetchall() == before


def test_refused_install_leaves_every_policy_untouched(owner_conn):
    before = owner_conn.execute(POLICIES).fetchall()
    owner_conn.rollback()
    with pytest.raises(UnverifiedPolicy):
        install(owner_conn)
    assert owner_conn.execute(POLICIES).fetchall() == before


def test_every_unverified_install_logs_a_warning(owner_conn, caplog):
    # Reinstalls the same rendered policies, so the shared database is unchanged.
    with caplog.at_level(logging.WARNING, logger="adce.compiler.install"):
        installed = install(owner_conn, allow_unverified_pre_m6=True)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "UNVERIFIED" in warnings[0].getMessage()
    assert all(t in warnings[0].getMessage() for t in installed)
