import pytest

from adce.compiler.install import UnverifiedPolicy, install

POLICIES = "SELECT polrelid::regclass::text, polname, oid FROM pg_policy ORDER BY 1, 2"


def test_refused_install_leaves_every_policy_untouched(owner_conn):
    before = owner_conn.execute(POLICIES).fetchall()
    owner_conn.rollback()
    with pytest.raises(UnverifiedPolicy):
        install(owner_conn)
    assert owner_conn.execute(POLICIES).fetchall() == before
