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


def test_verify_endpoint_has_no_anchors_member_unless_verification_is_configured(monkeypatch):
    monkeypatch.delenv("ANCHOR_READER_URI", raising=False)
    assert "anchors" not in TestClient(app).post("/v1/audit/verify").json()


def test_verify_endpoint_reports_the_anchors_when_configured(app_conn, anchor_env):
    from adce.audit import anchor

    anchor.anchor_now("timer", private_key=anchor_env["key"], writer_uri=anchor_env["writer"],
                      database=anchor_env["db"])
    body = TestClient(app).post("/v1/audit/verify").json()
    assert body["valid"] is True
    assert body["anchors"]["valid"] is True and body["anchors"]["anchorsChecked"] == 1
    assert body["anchors"]["entriesAfterLastAnchor"] == 0


def test_verify_endpoint_says_so_when_the_anchor_store_cannot_be_read(anchor_env, monkeypatch):
    monkeypatch.setenv("ANCHOR_READER_URI", "mongodb://anchor_reader:x@127.0.0.1:1/?authSource=x")
    monkeypatch.setenv("ANCHOR_TIMEOUT_MS", "300")
    body = TestClient(app).post("/v1/audit/verify").json()
    assert body["valid"] is True and body["anchors"]["status"] == "unavailable"
