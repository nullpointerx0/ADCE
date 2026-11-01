from fastapi.testclient import TestClient

from adce.api.main import app
from adce.compiler.install import governed_tables, policy_specs, table_categories


def test_health_reports_both_stores_up():
    body = TestClient(app).get("/v1/health").json()
    assert body["postgres"] == "up"
    assert body["mongo"] == "up"
    assert body["status"] == "ok"
    assert isinstance(body["pendingErasureTasks"], int)


def test_health_counts_every_installed_policy_as_unverified_before_m6(owner_conn):
    # DECISIONS.md D8 condition 2: rendering from semantics.py is not
    # verification. Until M6 records FAITHFUL results, every installed policy
    # (read and write, on every governed table) counts as unverified, so M6's
    # "done when" (this reaching 0) stays observable.
    tables = governed_tables(owner_conn)
    assert len(tables) == 4
    categories = table_categories(owner_conn, tables)
    expected = sum(len(policy_specs(t, categories[t])) for t in tables)
    assert expected == 24
    assert TestClient(app).get("/v1/health").json()["unverifiedPolicies"] == expected
