import logging

import pytest

from adce.compiler.install import UnverifiedPolicy, install

POLICIES = "SELECT polrelid::regclass::text, polname, oid FROM pg_policy ORDER BY 1, 2"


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
