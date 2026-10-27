from fastapi.testclient import TestClient

from adce.api.main import app


def test_health_reports_both_stores_up():
    body = TestClient(app).get("/v1/health").json()
    assert body["postgres"] == "up"
    assert body["mongo"] == "up"
    assert body["status"] == "ok"
    assert isinstance(body["pendingErasureTasks"], int)


def test_health_counts_hand_written_policies_as_unverified():
    # The four reference policies have no verified policy_version behind them.
    assert TestClient(app).get("/v1/health").json()["unverifiedPolicies"] >= 4
