# Flow: audit anchoring after events such as withdrawal.
# Reads: PostgreSQL chain, local signing keys and MongoDB anchors.
# Writes: signed anchor records to MongoDB; provisioning manages store users and roles.
# Security: an external signed head helps detect rewrites or removed tails.
# Demo: The audit chain.
"""Audit chain anchors (M5): the chain's head, recorded where the database cannot rewrite it.

    python -m adce.audit.anchor keygen        make this clone's anchor signing key (seed/anchor_keys/)
    python -m adce.audit.anchor provision     create the anchor store's roles and users (idempotent)
    python -m adce.audit.anchor once          anchor the current head now
    python -m adce.audit.anchor loop [--interval SECONDS]   anchor whenever the head has moved
    python -m adce.audit.anchor verify        chain plus every anchor; exit 1 if broken
    python -m adce.audit.anchor reset         empty the store (the seed does this when it reloads)

The hash chain (adce.audit.chain) detects an edited or deleted entry at that
entry. It does not detect a rewrite recomputed from an edit onward, or a cut
tail. An anchor closes both up to itself: a signed record of (chain position,
head hash), written to a separate MongoDB with authentication on.

- Position is the entry's place along the prev_hash links from the genesis
  entry, found by walking, not read from a stored counter.
- The payload is signed with ES256 by a key that lives on the application's
  side, in files (``ANCHOR_KEY_DIR``), never in PostgreSQL. The signing input is
  ``adce-anchor-v1:`` followed by the RFC 8785 form of the payload.
- The application writes with ``anchor_writer``, whose only privilege is
  ``insert`` on the ``anchors`` collection: it cannot read, update, delete or
  drop. Verification reads with ``anchor_reader`` (``find`` only).
- An anchor is written after the transaction that produced the head has
  committed (an anchor of a head that rolled back would later look like a
  rewrite), and only for a chain that verifies. At a withdrawal it is written
  before the response; if the store is unreachable the withdrawal still stands,
  the response says so and the timer takes the head up. Otherwise anchoring is on a
  timer (``loop``), and only when the head has moved.
- Verification checks every anchor, not just the last. An anchor whose
  signature does not verify is rejected and counted, never trusted; two valid
  anchors for one position with different hashes are BROKEN.

What anchors do not cover, stated plainly:

- Entries added after the last anchor are covered by the chain alone: a rewrite
  or cut confined to them is not detected. The gap is whatever accrued since the
  last anchor, and is bounded by the timer interval only while the timer runs.
- Someone who controls PostgreSQL, the anchor store (its admin credential
  included) and the signing key can rewrite the chain and forge anchors.
- The anchor store is a second MongoDB on the same Compose host here; on this
  one-machine setup the database, the store and the key share a machine.
"""

import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError

from adce.audit import chain
from adce.db import config
from adce.ingest.signing import b64url_decode, b64url_encode

COLLECTION = "anchors"
PAYLOAD_KEYS = {"v", "chainPosition", "headHash", "anchoredAt", "reason"}
PAYLOAD_VERSION = 1
SIGNING_PREFIX = b"adce-anchor-v1:"
KEY_STEM = "anchor_es256"
DEFAULT_KEY_DIR = Path(__file__).resolve().parents[3] / "seed" / "anchor_keys"
DEFAULT_INTERVAL_SECONDS = 60  # a chosen setting, not a measurement

# (user, role, privilege, password variable, dev password); the store's root user is
# created by the image from ANCHOR_ADMIN_PASSWORD (docker-compose.yml).
USERS = {
    "anchor_writer": ("anchor_insert", "insert", "ANCHOR_WRITER_PASSWORD", "devanchorwriter"),
    "anchor_reader": ("anchor_find", "find", "ANCHOR_READER_PASSWORD", "devanchorreader"),
}


class AnchorStoreUnavailable(RuntimeError):
    """Signals that the MongoDB anchor store could not be read. The caller can report unavailability
    instead of claiming verification passed."""
    pass  # noqa: PIE790 -- keep the original class body.


class AnchorKeyMissing(RuntimeError):
    """Signals that an expected local anchor key could not be read. The caller can report anchoring or
    verification as unavailable."""
    pass  # noqa: PIE790 -- keep the original class body.


# ------------------------------------------------------------------ keys and signatures

def key_dir() -> Path:
    """Return the configured local key directory or its default. It reads an environment setting and
    does not access database data."""
    return Path(os.environ.get("ANCHOR_KEY_DIR") or DEFAULT_KEY_DIR)


def _private_path(directory: Path) -> Path:
    return directory / f"{KEY_STEM}_private.pem"


def _public_path(directory: Path) -> Path:
    return directory / f"{KEY_STEM}_public.pem"


def write_key_pair(directory: Path, private_key) -> list[Path]:
    """Write ``private_key`` and its public half into ``directory``. Refuses to overwrite.

    Viva: Take a directory and private key and write the private and public PEM files. Return their
    paths; raise FileExistsError rather than overwrite an existing key. It does not write a
    database."""
    directory.mkdir(parents=True, exist_ok=True)
    private, public = _private_path(directory), _public_path(directory)
    if private.exists() or public.exists():
        raise FileExistsError(f"anchor keys already exist in {directory}; to rotate, delete them first")
    fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
    public.write_bytes(private_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return [private, public]


def generate_key_pair(directory: Path | None = None) -> list[Path]:
    """Take an optional directory, generate a P-256 key pair and return its file paths. It refuses to
    overwrite existing key files and does not modify a database."""
    return write_key_pair(directory or key_dir(), ec.generate_private_key(ec.SECP256R1()))


def load_private_key(directory: Path | None = None):
    """Take an optional key directory and return the private signing key. Raise AnchorKeyMissing on a
    file access error; malformed key errors can propagate. No database is changed."""
    path = _private_path(directory or key_dir())
    try:
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    except OSError as exc:
        raise AnchorKeyMissing(f"no anchor signing key at {path}; run `make anchor-keys`") from exc


def load_public_key(directory: Path | None = None):
    """Take an optional key directory and return the public verification key. Raise AnchorKeyMissing on
    a file access error; malformed key errors can propagate. No database is changed."""
    path = _public_path(directory or key_dir())
    try:
        return serialization.load_pem_public_key(path.read_bytes())
    except OSError as exc:
        raise AnchorKeyMissing(f"no anchor public key at {path}; run `make anchor-keys`") from exc


def key_id(public_key) -> str:
    """Take a public key and return a short SHA-256 identifier derived from its encoded form. No
    database is accessed."""
    der = public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()[:16]


def _signing_input(payload: dict) -> bytes:
    return SIGNING_PREFIX + rfc8785.dumps(payload)


def make_anchor(position: int, head_hash: str, reason: str, private_key, now: datetime | None = None) -> dict:
    """Take a chain position, head hash, reason, private key and optional time. Return a signed anchor
    document without storing it. It does not change a database."""
    payload = {"v": PAYLOAD_VERSION, "chainPosition": position, "headHash": head_hash,
               "anchoredAt": (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "reason": reason}
    r, s = decode_dss_signature(private_key.sign(_signing_input(payload), ec.ECDSA(hashes.SHA256())))
    return {"payload": payload, "signature": b64url_encode(r.to_bytes(32) + s.to_bytes(32)),
            "keyId": key_id(private_key.public_key())}


def signature_valid(doc: dict, public_key) -> bool:
    """True only for a well-formed anchor signed by ``public_key``'s owner.

    Viva: Take an anchor document and public key and return whether the format and signature are
    valid. Invalid values return False; no database is accessed."""
    try:
        payload = doc["payload"]
        if set(payload) != PAYLOAD_KEYS or payload["v"] != PAYLOAD_VERSION:
            return False
        position, head = payload["chainPosition"], payload["headHash"]
        if (not isinstance(position, int) or isinstance(position, bool) or position < 1
                or not isinstance(head, str) or len(head) != 64):
            return False
        if doc.get("keyId") != key_id(public_key):
            return False
        raw = b64url_decode(doc["signature"])
        if len(raw) != 64:
            return False
        der = encode_dss_signature(int.from_bytes(raw[:32]), int.from_bytes(raw[32:]))
        public_key.verify(der, _signing_input(payload), ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, KeyError, TypeError, ValueError):
        return False


# ------------------------------------------------------------------ the store

def _timeout(timeout_ms: int | None) -> int:
    return timeout_ms or int(os.environ.get("ANCHOR_TIMEOUT_MS", "3000"))


def _admin_timeout() -> int:
    """Provisioning may wait for a store that is still starting; ANCHOR_TIMEOUT_MS overrides."""
    return int(os.environ.get("ANCHOR_TIMEOUT_MS", "15000"))


def _client(uri: str, timeout_ms: int | None = None) -> MongoClient:
    return MongoClient(uri, serverSelectionTimeoutMS=_timeout(timeout_ms))


def provision(admin_uri: str, database: str) -> None:
    """Create the two roles, the two users and the collection. Safe to repeat. Needs the admin credential.

    Viva: Take an admin URI and database name. Create or update MongoDB anchor roles and users and
    ensure the collection exists. It needs administrative credentials and may propagate store
    errors."""
    with _client(admin_uri, _admin_timeout()) as client:
        db = client[database]
        for user, (role, action, password_var, default) in USERS.items():
            privileges = [{"resource": {"db": database, "collection": COLLECTION}, "actions": [action]}]
            try:
                db.command("createRole", role, privileges=privileges, roles=[])
            except OperationFailure as exc:
                if exc.code != 51002:  # the role exists
                    raise
                db.command("updateRole", role, privileges=privileges, roles=[])
            password = os.environ.get(password_var, default)
            try:
                db.command("createUser", user, pwd=password, roles=[{"role": role, "db": database}])
            except OperationFailure as exc:
                if exc.code != 51003:  # the user exists
                    raise
                db.command("updateUser", user, pwd=password, roles=[{"role": role, "db": database}])
        if COLLECTION not in db.list_collection_names():
            db.create_collection(COLLECTION)


def reset(admin_uri: str, database: str) -> None:
    """Empty the store. A deliberate act with the admin credential: the seed does it when it
    reloads, because it also restarts the audit chain from its genesis entry.

    Viva: Take an admin URI and database name. Drop and recreate the MongoDB anchor collection; this
    deliberately discards its anchors. It returns None and may propagate store errors."""
    with _client(admin_uri, _admin_timeout()) as client:
        db = client[database]
        db[COLLECTION].drop()
        db.create_collection(COLLECTION)


def publish(doc: dict, writer_uri: str, database: str, timeout_ms: int | None = None) -> None:
    """Take a signed document, writer URI and database name. Insert a copy into MongoDB and return
    None; store errors propagate. The writer role is limited to inserting anchors."""
    with _client(writer_uri, timeout_ms) as client:
        client[database][COLLECTION].insert_one(dict(doc))


def read_anchors(reader_uri: str, database: str, timeout_ms: int | None = None) -> list[dict]:
    """Take a reader URI, database and optional timeout. Return MongoDB anchor documents without
    internal IDs; raise AnchorStoreUnavailable on a MongoDB error. It writes nothing."""
    try:
        with _client(reader_uri, timeout_ms) as client:
            return [{k: v for k, v in d.items() if k != "_id"} for d in client[database][COLLECTION].find({})]
    except PyMongoError as exc:
        raise AnchorStoreUnavailable(str(exc)) from exc


# ------------------------------------------------------------------ anchoring

def _snapshot(conn) -> tuple[dict, list[str]]:
    rows = conn.execute(chain.ENTRIES).fetchall()
    return chain.verify_rows(rows), chain.hashes_of(rows)


def _anchor_snapshot(result, hashes_, reason, key, writer_uri, database, timeout_ms) -> dict:
    if not result["valid"]:
        return {"status": "refused", "detail": "the chain does not verify, so its head is not anchored",
                "firstBadEventId": result.get("firstBadEventId")}
    if not hashes_:
        return {"status": "empty", "detail": "the chain has no entries"}
    doc = make_anchor(len(hashes_), hashes_[-1], reason, key)
    try:
        publish(doc, writer_uri, database, timeout_ms)
    except PyMongoError as exc:
        return {"status": "unavailable", "detail": f"the anchor store did not take the anchor: {exc}"}
    return {"status": "anchored", "chainPosition": len(hashes_), "headHash": hashes_[-1],
            "anchoredAt": doc["payload"]["anchoredAt"], "reason": reason}


def anchor_now(reason: str, *, conn=None, private_key=None, writer_uri: str | None = None,
               database: str | None = None, timeout_ms: int | None = None) -> dict:
    """Anchor the chain's current head. Never raises: the outcome is the ``status`` of the result
    (``anchored``, ``refused``, ``empty`` or ``unavailable``), so that a withdrawal's response can say
    what happened without the withdrawal depending on it.

    Viva: Take a reason and optional connection, signing key and store settings. Read and verify the
    PostgreSQL chain, then publish a signed head to MongoDB when possible. Return a status
    dictionary so withdrawal can report unavailable anchoring."""
    try:
        key = private_key or load_private_key()
    except AnchorKeyMissing as exc:
        return {"status": "unavailable", "detail": str(exc)}
    try:
        if conn is None:
            with psycopg.connect(config.app_dsn()) as own:
                result, hashes_ = _snapshot(own)
        else:
            result, hashes_ = _snapshot(conn)
    except psycopg.Error as exc:
        return {"status": "unavailable", "detail": f"the audit log could not be read: {exc}"}
    return _anchor_snapshot(result, hashes_, reason, key, writer_uri or config.anchor_writer_uri(),
                            database or config.anchor_database(), timeout_ms)


class Anchorer:
    """The timer's side: anchor only when the head has moved since the last anchor this object wrote.

    Viva: Keeps the last head published by this timer instance. It avoids repeatedly anchoring an
    unchanged chain; tick may read PostgreSQL and write MongoDB."""

    def __init__(self, private_key=None, writer_uri: str | None = None, database: str | None = None,
                 timeout_ms: int | None = None):
        self._key, self._writer, self._db, self._timeout = private_key, writer_uri, database, timeout_ms
        self._last: tuple[int, str] | None = None

    def tick(self, conn=None) -> dict:
        """Take an optional connection. Check the chain and publish when the head has moved;
        return a status dictionary. The cached last head belongs only to this object."""
        try:
            key = self._key or load_private_key()
            if conn is None:
                with psycopg.connect(config.app_dsn()) as own:
                    result, hashes_ = _snapshot(own)
            else:
                result, hashes_ = _snapshot(conn)
        except AnchorKeyMissing as exc:
            return {"status": "unavailable", "detail": str(exc)}
        except psycopg.Error as exc:
            return {"status": "unavailable", "detail": f"the audit log could not be read: {exc}"}
        head = (len(hashes_), hashes_[-1]) if hashes_ else None
        if result["valid"] and head is not None and head == self._last:
            return {"status": "unchanged", "chainPosition": head[0], "headHash": head[1]}
        outcome = _anchor_snapshot(result, hashes_, "timer", key, self._writer or config.anchor_writer_uri(),
                                   self._db or config.anchor_database(), self._timeout)
        if outcome["status"] == "anchored":
            self._last = head
        return outcome


# ------------------------------------------------------------------ verification

# Compare signed external positions and hashes with the independently checked database chain.
def verify_anchored(conn, anchors: list[dict], public_key) -> dict:
    """The chain, then every anchor with a valid signature against it.

    ``valid`` is False when the chain does not verify, when two valid anchors disagree about one
    position, when the chain is shorter than an anchor's position (a cut tail) or when the entry at an
    anchor's position has a different hash (a rewrite). ``anchored`` says whether any valid anchor
    exists: a chain with none is verified by the chain alone, and is reported as such.

    Viva: Take a PostgreSQL connection, anchor documents and public key. Verify the chain and
    compare valid signed anchors with its positions; return a result and any failure. It reads
    PostgreSQL and does not write either database."""
    rows = conn.execute(chain.ENTRIES).fetchall()
    chain_result = chain.verify_rows(rows)
    along = chain.hashes_of(rows)
    good = [a for a in anchors if signature_valid(a, public_key)]
    out = {"valid": True, "anchored": bool(good), "anchorsChecked": len(good),
           "rejectedAnchors": len(anchors) - len(good), "chain": chain_result,
           "entriesInChain": len(along), "lastAnchor": None, "entriesAfterLastAnchor": None}
    if good:
        last = max(good, key=lambda a: (a["payload"]["chainPosition"], a["payload"]["anchoredAt"]))["payload"]
        out["lastAnchor"] = {k: last[k] for k in ("chainPosition", "headHash", "anchoredAt", "reason")}
    seen: dict[int, dict] = {}
    for a in good:
        p = a["payload"]
        if p["chainPosition"] in seen and seen[p["chainPosition"]]["headHash"] != p["headHash"]:
            return {**out, "valid": False, "failure": "CONFLICTING_ANCHORS",
                    "firstFailingAnchor": {"chainPosition": p["chainPosition"]},
                    "reason": "two signed anchors record different hashes for the same chain position"}
        seen[p["chainPosition"]] = p
    if not chain_result["valid"]:
        return {**out, "valid": False, "failure": "CHAIN_INVALID", "reason": chain_result["reason"]}
    for position in sorted(seen):
        p = seen[position]
        failing = {"chainPosition": position, "anchoredAt": p["anchoredAt"], "reason": p["reason"]}
        if position > len(along):
            return {**out, "valid": False, "failure": "CHAIN_SHORTER_THAN_ANCHOR", "firstFailingAnchor": failing,
                    "reason": f"the chain has {len(along)} entries; an anchor signed at {p['anchoredAt']}"
                              f" records position {position}: the tail was cut"}
        if along[position - 1] != p["headHash"]:
            return {**out, "valid": False, "failure": "ANCHOR_HASH_MISMATCH", "firstFailingAnchor": failing,
                    "reason": f"the entry at position {position} has a different hash from the one anchored"
                              f" at {p['anchoredAt']}: the chain was rewritten from there or before"}
    if out["lastAnchor"]:
        out["entriesAfterLastAnchor"] = max(0, len(along) - out["lastAnchor"]["chainPosition"])
    return out


def verify_configured(conn, reader_uri: str | None = None, database: str | None = None) -> dict:
    """Verification with the store and key this deployment is configured with. Never raises.

    Viva: Take a PostgreSQL connection and optional store settings. Read configured anchors and key,
    then return the verification result or an unavailable status. It writes no database data."""
    try:
        public = load_public_key()
        found = read_anchors(reader_uri or config.anchor_reader_uri(), database or config.anchor_database())
    except AnchorKeyMissing as exc:
        return {"status": "unavailable", "detail": str(exc)}
    except AnchorStoreUnavailable as exc:
        return {"status": "unavailable", "detail": f"the anchor store could not be read: {exc}"}
    return verify_anchored(conn, found, public)


# ------------------------------------------------------------------ command line

def main(argv: list[str]) -> int:
    """Take an anchor command and arguments, print JSON and return an exit code. Depending on the
    command it may provision, reset, publish or verify the MongoDB anchor store."""
    command = argv[0] if argv else "verify"
    if command == "keygen":
        try:
            for path in generate_key_pair():
                print(f"wrote {path}")
        except FileExistsError as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if command == "provision":
        provision(config.anchor_admin_uri(), config.anchor_database())
        print(f"anchor store provisioned: database {config.anchor_database()}, users anchor_writer and anchor_reader")
        return 0
    if command == "reset":
        reset(config.anchor_admin_uri(), config.anchor_database())
        print("anchor store emptied")
        return 0
    if command == "once":
        result = anchor_now("timer")
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "anchored" else 1
    if command == "loop":
        interval = DEFAULT_INTERVAL_SECONDS
        if "--interval" in argv:
            interval = float(argv[argv.index("--interval") + 1])
        anchorer = Anchorer()
        while True:
            print(json.dumps({"at": datetime.now(UTC).isoformat(timespec="seconds"), **anchorer.tick()}),
                  flush=True)
            time.sleep(interval)
    if command == "verify":
        with psycopg.connect(config.app_dsn()) as conn:
            result = verify_configured(conn)
        print(json.dumps(result, indent=2))
        return 0 if result.get("valid") else 1
    print(f"unknown command {command!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
