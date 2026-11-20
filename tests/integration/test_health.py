from fastapi.testclient import TestClient

from adce.api.main import app
from adce.compiler.install import governed_tables, policy_specs, table_categories


def test_health_reports_both_stores_up():
    body = TestClient(app).get("/v1/health").json()
    assert body["postgres"] == "up"
    assert body["mongo"] == "up"
    assert body["status"] == "ok"
    assert isinstance(body["pendingErasureTasks"], int)


def test_health_counts_every_installed_policy_as_verified(owner_conn):
    # DECISIONS.md D8 condition 2 and M6's "done when": every installed policy
    # (read and write, on every governed table) has a FAITHFUL result for the
    # exact text PostgreSQL enforces, so unverifiedPolicies reads 0.
    tables = governed_tables(owner_conn)
    assert len(tables) == 4
    categories = table_categories(owner_conn, tables)
    expected = sum(len(policy_specs(t, categories[t])) for t in tables)
    assert expected == 24
    body = TestClient(app).get("/v1/health").json()
    assert (body["verifiedPolicies"], body["unverifiedPolicies"], body["failedVerifications"]) == (
        expected, 0, 0)


def test_reseeding_keeps_the_proof_records(owner_conn):
    # make seed reloads every consent table; the installation records say which
    # installed text was proven, so a reseed must not turn verified policies
    # into unverified ones (found when make migrate ran before make seed).
    import os

    from adce.db import config
    from adce.seed.generate import DEFAULT_SEED, build_dataset, load

    owner_conn.rollback()
    before = owner_conn.execute(
        "SELECT count(*) FROM consent.policy_version p JOIN consent.verification_result v USING (policy_id)"
    ).fetchone()[0]
    owner_conn.commit()  # release the lock, or the reload's TRUNCATE waits on this session
    load(build_dataset(int(os.environ.get("SEED", DEFAULT_SEED))), config.superuser_dsn())
    after = owner_conn.execute(
        "SELECT count(*) FROM consent.policy_version p JOIN consent.verification_result v USING (policy_id)"
    ).fetchone()[0]
    assert after == before > 0
    body = TestClient(app).get("/v1/health").json()
    assert body["unverifiedPolicies"] == 0
