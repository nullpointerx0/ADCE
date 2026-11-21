"""Signed ingestion over HTTP: group F attacks and the M2 round trip (SIGNING.md, API.md).

Every request goes through the real route handlers (FastAPI's in-process
client) to the live PostgreSQL and MongoDB. Two Consent Managers with fresh
throwaway keys are registered for the module and removed afterwards, with
everything ingested under them, so the seeded database ends as it began.

Each attack asserts the HTTP code and error, and that nothing was written:
no PostgreSQL row of any consent table changed and no evidence document was
stored. A rejection is recorded only in MongoDB ``cm_messages``.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from pymongo import MongoClient

from adce.api.main import app
from adce.db import config
from adce.ingest import signing

FMT = "%Y-%m-%dT%H:%M:%SZ"
COUNTED = ("consent.data_principal", "consent.consent_artefact", "consent.artefact_purpose",
           "consent.artefact_category", "consent.consent_event", "consent.erasure_task")


class CM:
    def __init__(self, conn, label):
        self.cm_id = str(uuid.uuid4())
        self.key = ec.generate_private_key(ec.SECP256R1())
        pem = self.key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        conn.execute(
            "INSERT INTO consent.consent_manager (cm_id, name, registration_no, public_key_pem, sig_alg,"
            " key_valid_from) VALUES (%s, %s, %s, %s, 'ES256', '2020-01-01')",
            (self.cm_id, f"test {label}", f"TEST-INGEST-{label}-{self.cm_id[:8]}", pem))

    def sign(self, doc):
        return signing.sign(doc, self.key, "ES256")


@pytest.fixture(scope="module")
def world():
    with psycopg.connect(config.superuser_dsn(), autocommit=True) as su:
        fiduciary = su.execute("SELECT fiduciary_id::text FROM consent.data_fiduciary LIMIT 1").fetchone()[0]
        head = su.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
        last_event = su.execute("SELECT coalesce(max(event_id), 0) FROM consent.consent_event").fetchone()[0]
        a, b = CM(su, "A"), CM(su, "B")
    yield {"fiduciary": fiduciary, "A": a, "B": b}
    with psycopg.connect(config.superuser_dsn()) as su, su.transaction():
        ids = [a.cm_id, b.cm_id]
        artefacts = [r[0] for r in su.execute(
            "SELECT artefact_id FROM consent.consent_artefact WHERE cm_id = ANY(%s::uuid[])", (ids,))]
        principals = [r[0] for r in su.execute(
            "SELECT DISTINCT principal_id FROM consent.consent_artefact WHERE cm_id = ANY(%s::uuid[])", (ids,))]
        su.execute("DELETE FROM consent.consent_event WHERE event_id > %s", (last_event,))
        su.execute("UPDATE consent.audit_chain_head SET hash = %s, event_id = %s", head)
        su.execute("DELETE FROM consent.erasure_task WHERE artefact_id = ANY(%s)", (artefacts,))
        su.execute("DELETE FROM consent.withdrawal_fence WHERE artefact_id = ANY(%s)", (artefacts,))
        su.execute("UPDATE consent.consent_artefact SET supersedes_id = NULL WHERE artefact_id = ANY(%s)"
                   " AND false", (artefacts,))  # supersedes_id is immutable; deletion order handles it
        su.execute("ALTER TABLE consent.consent_artefact DISABLE TRIGGER consent_artefact_lineage")
        su.execute("DELETE FROM consent.consent_artefact WHERE artefact_id = ANY(%s)", (artefacts,))
        su.execute("ALTER TABLE consent.consent_artefact ENABLE TRIGGER consent_artefact_lineage")
        su.execute("DELETE FROM consent.data_principal WHERE principal_id = ANY(%s)"
                   " AND cm_handle LIKE 'ingest-test-%%'", (principals,))
        su.execute("DELETE FROM consent.consent_manager WHERE cm_id = ANY(%s::uuid[])", (ids,))
    with MongoClient(config.mongo_uri()) as client:
        db = client.get_default_database()
        db.artefacts_raw.delete_many({"cm_id": {"$in": ids}})
        db.cm_messages.delete_many({"source": "testclient"})


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def artefact(world, cm="A", **overrides):
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=1)
    doc = {
        "docType": "CONSENT_ARTEFACT",
        "artefactId": str(uuid.uuid4()),
        "version": 1,
        "consentManager": {"cmId": world[cm].cm_id, "handle": f"ingest-test-{uuid.uuid4().hex[:8]}@cm"},
        "principal": {"handle": ""},
        "fiduciary": {"fiduciaryId": world["fiduciary"]},
        "purposes": [{"code": "LOAN_ASSESSMENT", "text": "Assess a loan application"}],
        "categories": ["BANK_TRANSACTIONS", "ACCOUNT_DETAILS", "CONTACT_DETAILS"],
        "consentStart": start.strftime(FMT),
        "consentExpiry": (start + timedelta(days=365)).strftime(FMT),
        "dataLifeDays": 365,
    }
    doc["principal"]["handle"] = doc["consentManager"]["handle"]
    doc.update(overrides)
    return doc


def withdrawal(world, target, cm="A", handle="ingest-test@cm", **overrides):
    doc = {
        "docType": "CONSENT_WITHDRAWAL",
        "withdrawalId": str(uuid.uuid4()),
        "targetArtefactId": target,
        "consentManager": {"cmId": world[cm].cm_id, "handle": handle},
        "issuedAt": datetime.now(UTC).replace(microsecond=0).strftime(FMT),
    }
    doc.update(overrides)
    return doc


def body(doc) -> bytes:
    return json.dumps(doc).encode()


def snapshot():
    with psycopg.connect(config.superuser_dsn()) as conn:
        pg = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in COUNTED}
    with MongoClient(config.mongo_uri()) as client:
        db = client.get_default_database()
        return pg, db.artefacts_raw.count_documents({}), db.cm_messages.count_documents({})


def assert_refused(client, path, raw: bytes, status, code):
    pg, raw_docs, messages = snapshot()
    response = client.post(path, content=raw)
    assert response.status_code == status, response.text
    assert response.json()["error"] == code
    after_pg, after_raw, after_messages = snapshot()
    assert after_pg == pg, "a refused document changed PostgreSQL"
    assert after_raw == raw_docs, "a refused document was stored as evidence"
    assert after_messages == messages + 1, "the rejection was not recorded in cm_messages"
    return response.json()


def ingest(client, world, doc, cm="A"):
    response = client.post("/v1/artefacts", content=body(world[cm].sign(doc)))
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------- the round trip

def test_a_signed_artefact_round_trips_byte_identical(client, world):
    doc = world["A"].sign(artefact(world))
    raw = json.dumps(doc, indent=1).encode()  # any formatting: the signature is over JCS
    response = client.post("/v1/artefacts", content=raw)
    assert response.status_code == 201, response.text
    projected = client.get(f"/v1/artefacts/{doc['artefactId']}").json()
    assert projected["status"] == "ACTIVE" and projected["sourceDocId"] == doc["artefactId"]
    assert projected["purposes"] == ["LOAN_ASSESSMENT"]
    stored = client.get(f"/v1/artefacts/{doc['artefactId']}/raw")
    assert stored.content == raw  # evidence is the exact bytes received


def test_projection_writes_one_granted_event_chained_onto_the_log(client, world):
    with psycopg.connect(config.superuser_dsn()) as conn:
        head = conn.execute("SELECT hash FROM consent.audit_chain_head").fetchone()[0]
    result = ingest(client, world, artefact(world))
    with psycopg.connect(config.superuser_dsn()) as conn:
        event = conn.execute("SELECT event_type::text, prev_hash FROM consent.consent_event"
                             " WHERE artefact_id = %s", (result["artefactId"],)).fetchall()
    assert event == [("GRANTED", head)]


# ---------------------------------------------------------------- group F

def test_f1_invalid_signature_writes_nothing(client, world):
    doc = world["A"].sign(artefact(world))
    value = doc["signature"]["value"]
    doc["signature"]["value"] = ("A" if value[0] != "A" else "B") + value[1:]
    assert_refused(client, "/v1/artefacts", body(doc), 422, "SIGNATURE_INVALID")


def test_f2_purposes_altered_after_signing_are_refused(client, world):
    doc = world["A"].sign(artefact(world))
    doc["purposes"].append({"code": "CROSS_SELL", "text": "Offer other products"})
    assert_refused(client, "/v1/artefacts", body(doc), 422, "SIGNATURE_INVALID")


def test_f3_byte_identical_replay_is_idempotent(client, world):
    raw = body(world["A"].sign(artefact(world)))
    assert client.post("/v1/artefacts", content=raw).status_code == 201
    before = snapshot()
    again = client.post("/v1/artefacts", content=raw)
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert snapshot() == before  # no new rows, no new event, no new evidence


def test_f3_resigned_identical_artefact_is_a_duplicate_not_a_conflict(client, world):
    doc = artefact(world)
    assert client.post("/v1/artefacts", content=body(world["A"].sign(doc))).status_code == 201
    again = client.post("/v1/artefacts", content=body(world["A"].sign(doc)))  # ES256: a new signature
    assert again.status_code == 200 and again.json()["duplicate"] is True


def test_f4_same_id_different_content_is_a_conflict(client, world):
    doc = artefact(world)
    ingest(client, world, doc)
    changed = dict(doc, dataLifeDays=30)
    result = assert_refused(client, "/v1/artefacts", body(world["A"].sign(changed)), 409, "ARTEFACT_CONFLICT")
    assert result["existingDigest"] != result["receivedDigest"]


def test_f5_unregistered_consent_manager_is_refused(client, world):
    doc = artefact(world)
    doc["consentManager"]["cmId"] = str(uuid.uuid4())
    assert_refused(client, "/v1/artefacts", body(world["A"].sign(doc)), 422, "UNKNOWN_CM")


def test_f6_withdrawal_signed_by_another_consent_manager_is_refused(client, world):
    target = ingest(client, world, artefact(world))["artefactId"]
    doc = world["B"].sign(withdrawal(world, target, cm="B"))
    assert_refused(client, f"/v1/artefacts/{target}/withdraw", body(doc), 422, "WITHDRAWAL_ISSUER_MISMATCH")


def test_f7_expiry_before_start_is_refused(client, world):
    doc = artefact(world)
    doc["consentExpiry"], doc["consentStart"] = doc["consentStart"], doc["consentExpiry"]
    assert_refused(client, "/v1/artefacts", body(world["A"].sign(doc)), 422, "SCHEMA_INVALID")


def test_f8_cross_issuer_supersession_is_refused(client, world):
    old = ingest(client, world, artefact(world))["artefactId"]
    doc = artefact(world, cm="B", supersedes=old)
    assert_refused(client, "/v1/artefacts", body(world["B"].sign(doc)), 422, "CROSS_ISSUER_SUPERSESSION")


def test_f10_reordered_members_still_verify(client, world):
    # V5 over HTTP: the signature is over the canonical form, not the bytes.
    doc = world["A"].sign(artefact(world))
    reordered = dict(reversed(list(doc.items())))
    assert client.post("/v1/artefacts", content=body(reordered)).status_code == 201


def test_f10_fractional_seconds_are_refused(client, world):
    # V6 over HTTP: one encoding per instant.
    doc = artefact(world)
    doc["consentStart"] = doc["consentStart"].replace("Z", ".000Z")
    assert_refused(client, "/v1/artefacts", body(world["A"].sign(doc)), 422, "SCHEMA_INVALID")


def test_f10_an_artefacts_signature_is_not_a_withdrawals(client, world):
    # V10 over HTTP: domain separation.
    signed = world["A"].sign(artefact(world))
    target = ingest(client, world, artefact(world))["artefactId"]
    doc = withdrawal(world, target, signature=signed["signature"])
    assert_refused(client, f"/v1/artefacts/{target}/withdraw", body(doc), 422, "SIGNATURE_INVALID")


@pytest.mark.parametrize("change, code", [
    ({"surprise": 1}, "SCHEMA_INVALID"),                    # unknown member
    ({"supersedes": None}, "SCHEMA_INVALID"),               # explicit null
    ({"dataLifeDays": 2 ** 60}, "SCHEMA_INVALID"),          # huge number
    ({"dataLifeDays": 36501}, "SCHEMA_INVALID"),            # over the data-life cap
    ({"version": 1.5}, "SCHEMA_INVALID"),                   # not an integer
], ids=["unknown-member", "explicit-null", "huge-number", "data-life-cap", "float"])
def test_malformed_signed_documents_are_refused(client, world, change, code):
    doc = artefact(world)
    signature = world["A"].sign(doc)["signature"]
    doc.update(change)
    try:
        signed = world["A"].sign(doc)
    except Exception:  # noqa: BLE001  JCS cannot canonicalise it, so no one can sign it:
        signed = dict(doc, signature=signature)  # send it with a borrowed signature instead
    assert_refused(client, "/v1/artefacts", body(signed), 422, code)


def test_signature_alg_in_the_document_is_refused(client, world):
    doc = world["A"].sign(artefact(world))
    doc["signature"]["alg"] = "none"
    assert_refused(client, "/v1/artefacts", body(doc), 422, "SCHEMA_INVALID")


def test_unregistered_purpose_is_refused(client, world):
    doc = artefact(world, purposes=[{"code": "NOT_REGISTERED", "text": "x"}])
    assert_refused(client, "/v1/artefacts", body(world["A"].sign(doc)), 422, "UNKNOWN_PURPOSE")


def test_withdrawal_whose_signed_target_differs_from_the_path_is_refused(client, world):
    # Gate decision G2-1: SCHEMA_INVALID, no new code.
    a = ingest(client, world, artefact(world))["artefactId"]
    b = ingest(client, world, artefact(world))["artefactId"]
    doc = world["A"].sign(withdrawal(world, b))
    assert_refused(client, f"/v1/artefacts/{a}/withdraw", body(doc), 422, "SCHEMA_INVALID")


def test_an_oversized_body_is_refused_before_parsing(client):
    response = client.post("/v1/artefacts", content=b" " * (256 * 1024 + 1))
    assert response.status_code == 413


def test_evidence_store_down_means_503_and_nothing_projected(client, world, monkeypatch):
    monkeypatch.setenv("MONGO_URI", "mongodb://localhost:1/adce_evidence")
    raw = body(world["A"].sign(artefact(world)))
    with psycopg.connect(config.superuser_dsn()) as conn:
        before = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in COUNTED}
    response = client.post("/v1/artefacts", content=raw)
    assert response.status_code == 503 and response.json()["error"] == "EVIDENCE_STORE_UNAVAILABLE"
    with psycopg.connect(config.superuser_dsn()) as conn:
        after = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in COUNTED}
    assert after == before


# ---------------------------------------------------------------- withdrawal and supersession

def test_withdrawal_is_one_transaction_and_excludes_at_commit(client, world):
    doc = artefact(world)
    target = ingest(client, world, doc)["artefactId"]
    response = client.post(f"/v1/artefacts/{target}/withdraw",
                           content=body(world["A"].sign(withdrawal(world, target,
                                                                   handle=doc["principal"]["handle"]))))
    assert response.status_code == 202, response.text
    result = response.json()
    with psycopg.connect(config.superuser_dsn()) as conn:
        status = conn.execute("SELECT status::text FROM consent.consent_artefact WHERE artefact_id = %s",
                              (target,)).fetchone()[0]
        events = [r[0] for r in conn.execute(
            "SELECT event_type::text FROM consent.consent_event WHERE artefact_id = %s ORDER BY event_id",
            (target,))]
        task = conn.execute("SELECT reason, status::text, principal_id IS NOT NULL FROM consent.erasure_task"
                            " WHERE task_id = %s", (result["erasureTaskId"],)).fetchone()
    assert status == "WITHDRAWN" and events == ["GRANTED", "WITHDRAWN"]
    assert task == ("WITHDRAWAL", "PENDING", True)


def test_d6_withdrawing_twice_is_a_conflict_and_queues_no_second_task(client, world):
    target = ingest(client, world, artefact(world))["artefactId"]
    first = world["A"].sign(withdrawal(world, target))
    assert client.post(f"/v1/artefacts/{target}/withdraw", content=body(first)).status_code == 202
    second = world["A"].sign(withdrawal(world, target))
    assert_refused(client, f"/v1/artefacts/{target}/withdraw", body(second), 409, "INVALID_STATE_TRANSITION")
    with psycopg.connect(config.superuser_dsn()) as conn:
        tasks = conn.execute("SELECT count(*) FROM consent.erasure_task WHERE artefact_id = %s",
                             (target,)).fetchone()[0]
    assert tasks == 1


def test_supersession_through_ingestion_keeps_the_lineage(client, world):
    old = ingest(client, world, artefact(world))
    new = ingest(client, world, artefact(world, supersedes=old["artefactId"]))
    assert new["lineageId"] == old["lineageId"] == old["artefactId"]
    with psycopg.connect(config.superuser_dsn()) as conn:
        status = conn.execute("SELECT status::text FROM consent.consent_artefact WHERE artefact_id = %s",
                              (old["artefactId"],)).fetchone()[0]
    assert status == "SUPERSEDED"


def test_superseding_an_artefact_that_is_not_active_is_refused(client, world):
    old = ingest(client, world, artefact(world))["artefactId"]
    ingest(client, world, artefact(world, supersedes=old))
    doc = artefact(world, supersedes=old)  # a second successor would fork the lineage
    assert_refused(client, "/v1/artefacts", body(world["A"].sign(doc)), 409, "INVALID_STATE_TRANSITION")


# ---------------------------------------------------------------- the seed

def test_every_seeded_artefact_has_its_evidence(world):
    # FIXES.md item 12: invariants 5 and 9 hold for the seed.
    with psycopg.connect(config.superuser_dsn()) as conn:
        rows = conn.execute("SELECT artefact_id::text, source_doc_id FROM consent.consent_artefact"
                            " WHERE cm_id NOT IN (%s, %s)", (world["A"].cm_id, world["B"].cm_id)).fetchall()
    assert rows and all(doc_id == aid for aid, doc_id in rows)
    with MongoClient(config.mongo_uri()) as client:
        stored = {d["_id"] for d in client.get_default_database().artefacts_raw.find(
            {"kind": "CONSENT_ARTEFACT"}, {"_id": 1})}
    assert {aid for aid, _ in rows} <= stored


def test_reconciliation_projects_evidence_stranded_by_a_crash(client, world):
    # A crash between the MongoDB write and the PostgreSQL commit leaves
    # evidence without enforcement (ARCHITECTURE.md section 5); reconcile()
    # finds it, verifies it again and projects it.
    from adce.ingest import evidence, service

    doc = world["A"].sign(artefact(world))
    evidence.store_raw(doc["artefactId"], "CONSENT_ARTEFACT", json.dumps(doc), world["A"].cm_id)
    assert client.get(f"/v1/artefacts/{doc['artefactId']}").status_code == 404
    result = service.reconcile()
    assert result["projected"] >= 1
    assert client.get(f"/v1/artefacts/{doc['artefactId']}").json()["status"] == "ACTIVE"


# ---------------------------------------------------------------- anchoring at a withdrawal

def _withdraw(client, world):
    doc = artefact(world)
    target = ingest(client, world, doc)["artefactId"]
    response = client.post(f"/v1/artefacts/{target}/withdraw",
                           content=body(world["A"].sign(withdrawal(world, target,
                                                                   handle=doc["principal"]["handle"]))))
    return target, response


def test_a_withdrawal_anchors_the_chain_head_before_it_responds(client, world, anchor_env):
    from adce.audit import anchor, chain

    _, response = _withdraw(client, world)
    assert response.status_code == 202, response.text
    result = response.json()["auditAnchor"]
    assert result["status"] == "anchored"
    with psycopg.connect(config.app_dsn()) as conn:
        head = chain.verify(conn)
        found = anchor.read_anchors(anchor_env["reader"], anchor_env["db"])
        verdict = anchor.verify_anchored(conn, found, anchor_env["key"].public_key())
    assert result["chainPosition"] == head["entriesChecked"] and result["headHash"] == head["latestHash"]
    assert [a["payload"]["reason"] for a in found] == ["withdrawal"]
    assert verdict["valid"] and verdict["anchorsChecked"] == 1 and verdict["entriesAfterLastAnchor"] == 0


def test_a_withdrawal_stands_when_the_anchor_store_is_unreachable(client, world, anchor_env, monkeypatch):
    monkeypatch.setenv("ANCHOR_WRITER_URI", "mongodb://anchor_writer:x@127.0.0.1:1/?authSource=x")
    monkeypatch.setenv("ANCHOR_TIMEOUT_MS", "300")
    target, response = _withdraw(client, world)
    assert response.status_code == 202, response.text
    assert response.json()["auditAnchor"]["status"] == "unavailable"
    with psycopg.connect(config.superuser_dsn()) as conn:
        status = conn.execute("SELECT status::text FROM consent.consent_artefact WHERE artefact_id = %s",
                              (target,)).fetchone()[0]
    assert status == "WITHDRAWN"


def test_without_anchoring_the_response_has_no_anchor_member(client, world, monkeypatch):
    monkeypatch.delenv("ANCHOR_WRITER_URI", raising=False)
    _, response = _withdraw(client, world)
    assert response.status_code == 202 and "auditAnchor" not in response.json()


# ---------------------------------------------------------------- key destruction at a withdrawal (F3)

def test_a_withdrawal_deletes_the_lineages_key_from_the_store_before_it_responds(client, world, keys, monkeypatch):
    from adce.crypto import shred

    monkeypatch.setenv("KEY_SERVICE_URI", shred.service_uri())
    doc = artefact(world)
    ingested = ingest(client, world, doc)
    lineage = ingested["lineageId"]
    with psycopg.connect(config.superuser_dsn()) as su:
        shred.ensure_key(su, lineage)
        su.commit()
    assert shred.key_in_store(lineage)
    response = client.post(f"/v1/artefacts/{ingested['artefactId']}/withdraw",
                           content=body(world["A"].sign(withdrawal(world, ingested["artefactId"], handle=doc["principal"]["handle"]))))
    assert response.status_code == 202, response.text
    assert response.json()["keyDestruction"] == {"status": "destroyed"}
    assert not shred.key_in_store(lineage)
    with psycopg.connect(config.superuser_dsn()) as su:
        assert su.execute("SELECT destroyed_at IS NOT NULL FROM consent.lineage_key WHERE lineage_id = %s", (lineage,)).fetchone()[0]
        su.execute("DELETE FROM consent.lineage_key WHERE lineage_id = %s", (lineage,))
        su.commit()


def test_without_a_key_service_the_response_has_no_key_destruction_member(client, world, monkeypatch):
    monkeypatch.delenv("KEY_SERVICE_URI", raising=False)
    doc = artefact(world)
    ingested = ingest(client, world, doc)
    response = client.post(f"/v1/artefacts/{ingested['artefactId']}/withdraw",
                           content=body(world["A"].sign(withdrawal(world, ingested["artefactId"], handle=doc["principal"]["handle"]))))
    assert response.status_code == 202 and "keyDestruction" not in response.json()
