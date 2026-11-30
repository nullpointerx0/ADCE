# Flow: signed ingestion and withdrawal, before enforcement and later erasure.
# Reads: registered issuers and current consent in PostgreSQL.
# Writes: raw evidence to MongoDB and consent, events and tasks to PostgreSQL.
# Security: signed documents are verified before projection; database constraints still apply.
# Demo: Signed ingestion and Withdraw consent, live.
"""Ingestion: verify, store the evidence, project (SIGNING.md, ARCHITECTURE.md section 3).

Order, for an artefact (``ingest_artefact``):

1. Steps 1 to 8b of SIGNING.md section 3, in ``signing.verify``, reading keys,
   issuers and registered codes from the database as ``adce_ingest``.
2. Checks that need the database but write nothing: the fiduciary is the one
   this deployment serves; an artefact id already present is a duplicate (same
   content digest, 200) or a conflict (409); a superseded artefact must be the
   ACTIVE one of its lineage (409 otherwise).
3. Step 9: store the raw bytes in MongoDB, then project in one PostgreSQL
   transaction: principal, artefact (the lineage trigger derives its
   lineage), purposes, categories, and the GRANTED event; for a supersession
   also the old artefact's status and its SUPERSEDED event.

Nothing is written to PostgreSQL before step 3, and a rejected document is
recorded only in MongoDB ``cm_messages`` (CLAUDE.md invariant 5). If MongoDB
cannot be reached the answer is 503 and nothing is projected: evidence comes
before enforcement.

A withdrawal (``ingest_withdrawal``) follows the same order, and its
transaction sets the artefact WITHDRAWN, writes the WITHDRAWN event and queues
an erasure task with the principal's id, atomically (PRD FR4.1). Exclusion
holds from that commit: the policies read the status on every query.

When anchoring is configured (ANCHOR_WRITER_URI), the chain's head is then anchored
outside the database before the response, and the response carries ``auditAnchor``.
The withdrawal does not depend on it: an unreachable anchor store is reported, not an error.
"""

import logging
import uuid
from dataclasses import dataclass, field

import psycopg
from psycopg.types.json import Jsonb

from adce.audit import anchor
from adce.crypto import shred
from adce.db import config
from adce.ingest import evidence, signing

log = logging.getLogger("adce.ingest.service")

# Principal ids are derived from the Consent Manager handle, so the same
# person always gets the same id and the seed stays deterministic.
PRINCIPAL_NAMESPACE = uuid.UUID("3b0f1d8e-6c2a-4b7e-9f51-2d8c4a6e0b19")


def principal_id_for(handle: str) -> uuid.UUID:
    """Take a manager handle and return its deterministic UUID. This calculation does not access
    PostgreSQL or MongoDB."""
    return uuid.uuid5(PRINCIPAL_NAMESPACE, handle)


@dataclass
class Outcome:
    """Holds an HTTP-style status and response body from ingestion. Constructing it does not access a
    database."""
    status: int
    body: dict = field(default_factory=dict)


def _reject(raw: bytes, source: str, kind: str, code: str, status: int, detail: str,
            step=None, **extra) -> Outcome:
    evidence.record_rejection(raw, source, kind, code, detail)
    body = {"error": code, "detail": detail, **extra}
    if step is not None:
        body["step"] = step
    return Outcome(status, body)


def _verify(conn, raw: bytes, source: str, expected_type: str):
    try:
        verified = signing.verify(raw, signing.PgRegistry(conn))
    except signing.Rejected as rejected:
        return None, _reject(raw, source, expected_type, rejected.code, rejected.http_status,
                             rejected.detail, rejected.step)
    if verified.doc_type != expected_type:
        return None, _reject(raw, source, verified.doc_type, "SCHEMA_INVALID", 422,
                             f"expected a {expected_type} document here, got {verified.doc_type}", 3)
    return verified, None


def _actor(cm_id: str) -> str:
    return f"consent-manager:{cm_id}"


# Verify and store raw evidence before projecting accepted consent into PostgreSQL.
def ingest_artefact(raw: bytes, source: str = "unknown") -> Outcome:
    """Take raw signed consent and its source. Verify it, store raw evidence in MongoDB, then project
    accepted consent into PostgreSQL. Return an Outcome for acceptance, duplicate or refusal;
    evidence-store failure prevents projection."""
    with psycopg.connect(config.ingest_dsn()) as conn:
        verified, refused = _verify(conn, raw, source, "CONSENT_ARTEFACT")
        if refused:
            return refused
        doc = verified.document
        artefact_id = doc["artefactId"]
        digest = verified.content_digest

        if conn.execute("SELECT 1 FROM consent.data_fiduciary WHERE fiduciary_id = %s",
                        (doc["fiduciary"]["fiduciaryId"],)).fetchone() is None:
            return _reject(raw, source, "CONSENT_ARTEFACT", "SCHEMA_INVALID", 422,
                           "the artefact names a fiduciary this deployment does not serve", "8b")
        existing = conn.execute(
            "SELECT content_digest, status::text FROM consent.consent_artefact WHERE artefact_id = %s",
            (artefact_id,)).fetchone()
        if existing:
            if existing[0] == digest:
                return Outcome(200, {"artefactId": artefact_id, "status": existing[1],
                                     "duplicate": True, "contentDigest": digest})
            return _reject(raw, source, "CONSENT_ARTEFACT", "ARTEFACT_CONFLICT", 409,
                           "an artefact with this id and different content exists",
                           existingDigest=existing[0], receivedDigest=digest)
        supersedes = doc.get("supersedes")
        if supersedes:
            status = conn.execute("SELECT status::text FROM consent.consent_artefact WHERE artefact_id = %s",
                                  (supersedes,)).fetchone()[0]
            if status != "ACTIVE":
                return _reject(raw, source, "CONSENT_ARTEFACT", "INVALID_STATE_TRANSITION", 409,
                               f"the superseded artefact is {status}, not ACTIVE")
        conn.rollback()

        # Save the original signed bytes first. If this fails, do not create a PostgreSQL projection.
        try:
            evidence.store_raw(artefact_id, "CONSENT_ARTEFACT", raw.decode("utf-8"), verified.cm_id)
        except evidence.EvidenceUnavailable:
            return Outcome(503, {"error": "EVIDENCE_STORE_UNAVAILABLE",
                                 "detail": "the evidence store is unavailable; nothing was stored"})
        except ValueError as exc:
            return _reject(raw, source, "CONSENT_ARTEFACT", "ARTEFACT_CONFLICT", 409, str(exc))

        try:
            lineage = project_artefact(conn, verified)
        except psycopg.errors.IntegrityError as exc:
            # A concurrent request projected the same artefact or superseded the
            # same one first. The evidence stays; reconciliation sees it projected.
            conn.rollback()
            return _reject(raw, source, "CONSENT_ARTEFACT", "INVALID_STATE_TRANSITION", 409,
                           f"projection refused by the database: {exc.diag.message_primary}")
    return Outcome(201, {"artefactId": artefact_id, "status": "ACTIVE", "sourceDocId": artefact_id,
                         "contentDigest": digest, "lineageId": str(lineage)})


# Create the principal, artefact, purpose and category rows in one transaction.
def project_artefact(conn, verified) -> uuid.UUID:
    """Step 9's PostgreSQL half, in one transaction. Returns the lineage id.

    Viva: Take a PostgreSQL connection and verified artefact. Insert the principal, artefact,
    purpose, category and grant event in one transaction; return the lineage UUID. Integrity errors
    propagate and the transaction rolls back."""
    doc = verified.document
    handle = doc["principal"]["handle"]
    actor = _actor(verified.cm_id)
    with conn.transaction():
        conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)"
                     " ON CONFLICT DO NOTHING", (principal_id_for(handle), handle))
        found = conn.execute("SELECT principal_id FROM consent.data_principal WHERE cm_handle = %s",
                             (handle,)).fetchone()
        if found is None:  # the derived id belongs to an erased principal: a fresh one
            found = conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle)"
                                 " VALUES (%s, %s) RETURNING principal_id",
                                 (uuid.uuid4(), handle)).fetchone()
        supersedes = doc.get("supersedes")
        if supersedes:
            changed = conn.execute(
                "UPDATE consent.consent_artefact SET status = 'SUPERSEDED'"
                " WHERE artefact_id = %s AND status = 'ACTIVE'", (supersedes,)).rowcount
            if changed != 1:
                raise psycopg.errors.IntegrityError("the superseded artefact is no longer ACTIVE")
            conn.execute("INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload)"
                         " VALUES (%s, 'SUPERSEDED', %s, %s)",
                         (supersedes, actor, Jsonb({"supersededBy": doc["artefactId"]})))
        lineage = conn.execute(
            "INSERT INTO consent.consent_artefact (artefact_id, principal_id, fiduciary_id, cm_id,"
            " consent_start, consent_expiry, data_life_days, status, supersedes_id, source_doc_id,"
            " content_digest) VALUES (%s, %s, %s, %s, %s, %s, %s, 'ACTIVE', %s, %s, %s)"
            " RETURNING lineage_id",
            (doc["artefactId"], found[0], doc["fiduciary"]["fiduciaryId"], verified.cm_id,
             doc["consentStart"], doc["consentExpiry"], doc["dataLifeDays"], supersedes,
             doc["artefactId"], verified.content_digest)).fetchone()[0]
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO consent.artefact_purpose VALUES (%s, %s)",
                            [(doc["artefactId"], p["code"]) for p in doc["purposes"]])
            cur.executemany("INSERT INTO consent.artefact_category VALUES (%s, %s)",
                            [(doc["artefactId"], c) for c in doc["categories"]])
        conn.execute("INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload)"
                     " VALUES (%s, 'GRANTED', %s, %s)",
                     (doc["artefactId"], actor, Jsonb({"sourceDocId": doc["artefactId"],
                                                       "contentDigest": verified.content_digest})))
    return lineage


# Check the signed target and issuer before changing the artefact state.
def ingest_withdrawal(path_artefact_id: str, raw: bytes, source: str = "unknown") -> Outcome:
    """Take the path artefact ID, signed withdrawal and source. Verify target and issuer, store raw
    evidence, then apply withdrawal in PostgreSQL. Return an Outcome; configured key destruction and
    audit anchoring happen after the transaction."""
    with psycopg.connect(config.ingest_dsn()) as conn:
        verified, refused = _verify(conn, raw, source, "CONSENT_WITHDRAWAL")
        if refused:
            return refused
        doc = verified.document
        target = doc["targetArtefactId"]
        if target != path_artefact_id:
            # Gate decision G2-1: the signed target must be the artefact named in the path.
            return _reject(raw, source, "CONSENT_WITHDRAWAL", "SCHEMA_INVALID", 422,
                           "the signed targetArtefactId differs from the artefact in the path", 3)
        status = conn.execute("SELECT status::text FROM consent.consent_artefact WHERE artefact_id = %s",
                              (target,)).fetchone()[0]
        if status != "ACTIVE":
            return _reject(raw, source, "CONSENT_WITHDRAWAL", "INVALID_STATE_TRANSITION", 409,
                           f"the artefact is {status}, not ACTIVE")
        conn.rollback()
        # The withdrawal's raw evidence must be stored before its database state is changed.
        try:
            evidence.store_raw(doc["withdrawalId"], "CONSENT_WITHDRAWAL", raw.decode("utf-8"),
                               verified.cm_id)
        except evidence.EvidenceUnavailable:
            return Outcome(503, {"error": "EVIDENCE_STORE_UNAVAILABLE",
                                 "detail": "the evidence store is unavailable; nothing was stored"})
        except ValueError as exc:
            return _reject(raw, source, "CONSENT_WITHDRAWAL", "ARTEFACT_CONFLICT", 409, str(exc))
        result = apply_withdrawal(conn, verified)
        if result is None:
            return _reject(raw, source, "CONSENT_WITHDRAWAL", "INVALID_STATE_TRANSITION", 409,
                           "the artefact stopped being ACTIVE before the withdrawal applied")
    task_id, due_at, excluded_at = result
    response = {"artefactId": target, "status": "WITHDRAWN", "withdrawalId": doc["withdrawalId"],
                "excludedAt": excluded_at.isoformat(), "erasureTaskId": task_id,
                "dueAt": due_at.isoformat()}
    if config.key_service_configured():
        # F3: the lineage's key was marked destroyed in the withdrawal's own transaction (migration 032), so nothing
        # decrypts already; this deletes it from the key store. An unreachable store is reported, and `reconcile` retries.
        with psycopg.connect(config.ingest_dsn()) as conn:
            lineage = conn.execute("SELECT lineage_id FROM consent.consent_artefact WHERE artefact_id = %s", (target,)).fetchone()[0]
        response["keyDestruction"] = shred.destroy_for_withdrawal(lineage)
    if config.anchoring_configured():
        # After the commit, so the anchored head is never one that rolled back, and before the
        # response. The withdrawal has already taken effect: if the anchor store cannot take the
        # anchor this says so and the timer takes the head up (adce.audit.anchor).
        # Try to anchor the committed audit head before returning the withdrawal response.
        response["auditAnchor"] = anchor.anchor_now("withdrawal")
    return Outcome(202, response)


# Commit the withdrawal, audit event and erasure task together.
def apply_withdrawal(conn, verified):
    """Status, event and erasure task in one transaction (PRD FR4.1). Returns
    ``(task_id, due_at, excluded_at)``, or None if the artefact was no longer
    ACTIVE. ``excluded_at`` is the clock read just before commit.

    Viva: Take a PostgreSQL connection and verified withdrawal. Atomically mark active consent
    withdrawn, add an event and queue erasure. Return task and times, or None if the target is no
    longer active."""
    doc = verified.document
    target = doc["targetArtefactId"]
    with conn.transaction():
        row = conn.execute(
            "UPDATE consent.consent_artefact SET status = 'WITHDRAWN'"
            " WHERE artefact_id = %s AND status = 'ACTIVE' RETURNING principal_id",
            (target,)).fetchone()
        if row is None:
            return None
        conn.execute("INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload)"
                     " VALUES (%s, 'WITHDRAWN', %s, %s)",
                     (target, _actor(verified.cm_id), Jsonb({"withdrawalId": doc["withdrawalId"],
                                                             "issuedAt": doc["issuedAt"]})))
        task_id, due_at = conn.execute(
            "INSERT INTO consent.erasure_task (artefact_id, principal_id, reason, due_at)"
            " VALUES (%s, %s, 'WITHDRAWAL', clock_timestamp()) RETURNING task_id, due_at",
            (target, row[0])).fetchone()
        excluded_at = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    return task_id, due_at, excluded_at


def reconcile() -> dict:
    """Project stored evidence that has no artefact row (a crash between the
    MongoDB write and the PostgreSQL commit, ARCHITECTURE.md section 5).

    Viva: Read raw evidence from MongoDB and known IDs from PostgreSQL, then project eligible
    missing artefacts. Return counts; this recovers a projection missed after evidence was stored."""
    projected, skipped = 0, 0
    with psycopg.connect(config.ingest_dsn()) as conn:
        known = {str(r[0]) for r in conn.execute("SELECT artefact_id FROM consent.consent_artefact")}
        conn.rollback()
        for doc in evidence.raw_documents():
            if doc.get("kind") != "CONSENT_ARTEFACT" or doc["_id"] in known:
                continue
            try:
                verified = signing.verify(doc["raw"], signing.PgRegistry(conn))
                conn.rollback()
                project_artefact(conn, verified)
                projected += 1
            except (signing.Rejected, psycopg.Error) as exc:
                conn.rollback()
                log.warning("reconciliation could not project %s: %s", doc["_id"], exc)
                skipped += 1
    return {"projected": projected, "skipped": skipped}


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["reconcile"]:
        print("usage: python -m adce.ingest.service reconcile", file=sys.stderr)
        sys.exit(2)
    print(reconcile())
