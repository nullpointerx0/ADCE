"""POST /v1/audit/verify and GET /v1/audit/head (API.md), through the real routes in-process."""

from fastapi.testclient import TestClient

from adce.api.main import app
from adce.audit import chain


def test_verify_endpoint_reports_a_valid_chain(app_conn):
    body = TestClient(app).post("/v1/audit/verify").json()
    total = app_conn.execute("SELECT count(*) FROM consent.consent_event").fetchone()[0]
    assert body["valid"] is True and body["entriesChecked"] == total
    assert body["latestHash"] == chain.verify(app_conn)["latestHash"]


def test_head_endpoint_matches_the_chain_and_the_trigger_head(owner_conn):
    body = TestClient(app).get("/v1/audit/head").json()
    head = owner_conn.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
    # The head the walk computes is the head the trigger recorded.
    assert (body["latestHash"], body["latestEventId"]) == (head[0], head[1])
    assert body["valid"] is True and body["generatedAt"]


def test_verify_never_writes(app_conn):
    before = app_conn.execute("SELECT count(*), max(event_id) FROM consent.consent_event").fetchone()
    app_conn.rollback()
    TestClient(app).post("/v1/audit/verify")
    assert app_conn.execute("SELECT count(*), max(event_id) FROM consent.consent_event").fetchone() == before
