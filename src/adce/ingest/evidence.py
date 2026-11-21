"""The evidence store: raw signed documents in MongoDB (DATA_MODEL.md section 5).

``artefacts_raw`` keeps every accepted document exactly as received, as a
string, because the signature verifies only over those bytes; it is written
before projection and never updated (CLAUDE.md invariant 7). Withdrawals are
kept there too, keyed by their own ``withdrawalId``.

``cm_messages`` records rejected documents (SIGNING.md section 3). Recording
a rejection never changes the response, so every write here is best effort.
What is stored of a rejected document is bounded: its first
``REJECTION_KEEP_BYTES`` bytes, its full length and the sha256 of the whole,
and at most ``REJECTIONS_PER_MINUTE`` rejections per source are recorded, so
the evidence store cannot be filled by an unauthenticated sender. The two
limits are arbitrary, chosen to keep any one bad sender to a few hundred
kilobytes a minute, and are stated as such. Every rejection is logged
whether or not it reached MongoDB.
"""

import hashlib
import logging
import time
import uuid
from collections import defaultdict, deque
from datetime import UTC, datetime

from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError, PyMongoError

from adce.db import config

log = logging.getLogger("adce.ingest.evidence")

REJECTION_KEEP_BYTES = 16 * 1024
REJECTIONS_PER_MINUTE = 60
_recent: dict = defaultdict(deque)


class EvidenceUnavailable(RuntimeError):
    """MongoDB could not be reached; nothing may be projected (ARCHITECTURE.md section 5)."""


def _db():
    client = MongoClient(config.mongo_uri(), serverSelectionTimeoutMS=3000)
    return client, client.get_default_database()


def store_raw(doc_id: str, kind: str, raw: str, cm_id: str) -> str:
    """Store an accepted document. Returns ``"stored"``, or ``"present"`` when
    a document with this id and these exact bytes is already there (a retry
    after a crash between evidence and projection). Raises ``ValueError`` if a
    different document already holds the id, and ``EvidenceUnavailable``."""
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    try:
        client, db = _db()
        with client:
            try:
                db.artefacts_raw.insert_one({
                    "_id": doc_id, "kind": kind, "raw": raw, "raw_sha256": digest,
                    "received_at": datetime.now(UTC), "cm_id": cm_id, "signature_valid": True,
                })
                return "stored"
            except DuplicateKeyError:
                existing = db.artefacts_raw.find_one({"_id": doc_id}, {"raw_sha256": 1})
                if existing and existing.get("raw_sha256") == digest:
                    return "present"
                raise ValueError(f"evidence {doc_id} already holds a different document") from None
    except PyMongoError as exc:
        raise EvidenceUnavailable(str(exc)) from exc


def fetch_raw(doc_id: str) -> str | None:
    try:
        client, db = _db()
        with client:
            found = db.artefacts_raw.find_one({"_id": doc_id}, {"raw": 1})
            return found["raw"] if found else None
    except PyMongoError as exc:
        raise EvidenceUnavailable(str(exc)) from exc


def raw_documents() -> list[dict]:
    """Every stored document's id and kind, for reconciliation."""
    try:
        client, db = _db()
        with client:
            return list(db.artefacts_raw.find({}, {"_id": 1, "kind": 1, "raw": 1}))
    except PyMongoError as exc:
        raise EvidenceUnavailable(str(exc)) from exc


def _allowed(source: str) -> bool:
    now = time.monotonic()
    window = _recent[source]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= REJECTIONS_PER_MINUTE:
        return False
    window.append(now)
    return True


def record_rejection(raw: bytes, source: str, kind: str, code: str, detail: str) -> bool:
    """Best effort. Returns whether the rejection reached MongoDB."""
    log.warning("rejected %s from %s: %s %s", kind, source, code, detail)
    if not _allowed(source):
        log.warning("rejection from %s not recorded: over %d a minute", source, REJECTIONS_PER_MINUTE)
        return False
    try:
        client, db = _db()
        with client:
            db.cm_messages.insert_one({
                "_id": str(uuid.uuid4()), "kind": kind,
                "raw": raw[:REJECTION_KEEP_BYTES].decode("utf-8", errors="replace"),
                "raw_length": len(raw), "raw_sha256": hashlib.sha256(raw).hexdigest(),
                "source": source, "received_at": datetime.now(UTC), "outcome": code,
                "error": detail[:1024],
            })
        return True
    except PyMongoError as exc:
        log.warning("rejection not recorded, evidence store unavailable: %s", exc)
        return False


def reset() -> None:
    """Drop both collections. Used only by the seed, which reloads every
    consent table: the synthetic evidence goes with the synthetic data."""
    try:
        client, db = _db()
        with client:
            db.artefacts_raw.drop()
            db.cm_messages.drop()
    except PyMongoError as exc:
        raise EvidenceUnavailable(str(exc)) from exc
