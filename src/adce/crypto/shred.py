"""Per-lineage crypto-shredding (F3, FEATURES_V2.md).

    python -m adce.crypto.shred provision     create the key store's service user and collection (admin credential)
    python -m adce.crypto.shred reconcile     delete the key of every lineage PostgreSQL says was destroyed
    python -m adce.crypto.shred keygen        print a new KEK (64 hex characters) for ADCE_KEK

A designated column (``app.customer.national_id_enc``, registered in ``consent.encrypted_column``) holds
``nonce || AES-256-GCM(plaintext)`` under a per-lineage data key (DEK). The lineage is authenticated data, so a
ciphertext does not decrypt under another lineage's key. The DEK is wrapped the same way under the deployment key (KEK,
``ADCE_KEK``, 32 bytes in hex, from the environment, never in a database) and the wrapped DEK is kept in a key store
outside PostgreSQL: a ``lineage_keys`` collection of a keys database on the second MongoDB, reached by a service user
that can find, insert and remove in that collection and nothing else. PostgreSQL holds ciphertext and the metadata row
in ``consent.lineage_key`` (that a key existed, when it was destroyed): a backup or WAL segment of PostgreSQL holds
nothing that decrypts. That is the point of the separation; keeping the wrapped DEK in PostgreSQL, as FEATURES_V2
first designed, would put it in every backup taken before the withdrawal.

Destruction. A trigger on the artefact's status marks the lineage's key destroyed in the withdrawal's own transaction
(migration 032), so ``decrypt`` refuses from the moment of commit. The key is then deleted from the store, by
``destroy_for_withdrawal`` right after the commit when the ingestion route is configured for it (it never raises: an
unreachable store is reported and ``reconcile`` retries), and a ``reconcile`` run deletes any key whose lineage is
marked destroyed. Between the commit and the deletion the key still exists in the store but nothing in this module will
use it.

What this does not do, stated plainly:

- The guarantee is about the moment of destruction onward. A copy of the key store taken before it holds the wrapped
  DEK and, with the KEK, decrypts; so does a process that held the DEK in memory (the module caches DEKs, and the
  destroyed-flag check runs before the cache is used, so this module will not use it, but memory is not scrubbed).
- The KEK is in the application process. A production deployment would keep it in a KMS or HSM; that is not built.
- Lose the KEK and every designated column is unreadable: a total loss, not a graceful degradation.
- Decryption is in the application, not in a SQL function: the database cannot be asked to decrypt.
- The ciphertext column cannot be filtered or indexed, and is read through ``decrypt`` row by row.
- Only a withdrawal destroys a key; expiry and the data-life sweep delete rows but do not destroy keys.
"""

import os
import sys
from datetime import UTC, datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError

from adce.db import config

COLLECTION = "lineage_keys"
NONCE = 12
_cache: dict = {}


class KekMissing(RuntimeError):
    pass


class NoKey(RuntimeError):
    pass


class CorruptCiphertext(RuntimeError):
    pass


def _kek() -> bytes:
    value = os.environ.get("ADCE_KEK", "")
    if len(value) != 64:
        raise KekMissing("ADCE_KEK is not set to 32 bytes in hex; nothing is encrypted or decrypted without it (DECISIONS.md D12)")
    return bytes.fromhex(value)


def service_uri() -> str:
    return config.key_service_uri()


def _aad(lineage_id) -> bytes:
    return f"adce-lineage:{lineage_id}".encode()


def _seal(key: bytes, lineage_id, plaintext: bytes) -> bytes:
    nonce = os.urandom(NONCE)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, _aad(lineage_id))


def _open(key: bytes, lineage_id, blob: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(blob[:NONCE], blob[NONCE:], _aad(lineage_id))
    except InvalidTag as exc:
        raise CorruptCiphertext("the ciphertext does not authenticate under this key and lineage") from exc


# ------------------------------------------------------------------ the key store

def _client(uri: str | None = None, timeout_ms: int | None = None) -> MongoClient:
    return MongoClient(uri or service_uri(), serverSelectionTimeoutMS=timeout_ms or int(os.environ.get("ANCHOR_TIMEOUT_MS", "3000")))


def _collection(client: MongoClient):
    return client[config.key_database()][COLLECTION]


def provision(admin_uri: str, database: str) -> None:
    """The service user and the collection. Safe to repeat. Needs the store's admin credential."""
    with MongoClient(admin_uri, serverSelectionTimeoutMS=15000) as client:
        db = client[database]
        privileges = [{"resource": {"db": database, "collection": COLLECTION}, "actions": ["find", "insert", "remove"]}]
        try:
            db.command("createRole", "key_service_role", privileges=privileges, roles=[])
        except OperationFailure as exc:
            if exc.code != 51002:
                raise
            db.command("updateRole", "key_service_role", privileges=privileges, roles=[])
        password = os.environ.get("KEY_SERVICE_PASSWORD", "devkeyservice")
        roles = [{"role": "key_service_role", "db": database}]
        try:
            db.command("createUser", "key_service", pwd=password, roles=roles)
        except OperationFailure as exc:
            if exc.code != 51003:
                raise
            db.command("updateUser", "key_service", pwd=password, roles=roles)
        if COLLECTION not in db.list_collection_names():
            db.create_collection(COLLECTION)


def reset(admin_uri: str, database: str) -> None:
    """Empty the key store (the seed does this: its keys go with its data). Needs the admin credential."""
    with MongoClient(admin_uri, serverSelectionTimeoutMS=15000) as client:
        client[database][COLLECTION].drop()
        client[database].create_collection(COLLECTION)


def key_in_store(lineage_id) -> bool:
    with _client() as client:
        return _collection(client).find_one({"_id": str(lineage_id)}) is not None


def export_key_document(lineage_id) -> dict:
    """The key store's document for a lineage, as a backup of the store would hold it. For the test of the stated limit."""
    with _client() as client:
        return _collection(client).find_one({"_id": str(lineage_id)})


def _dek_from_document(document: dict, lineage_id) -> bytes:
    try:
        return _open(_kek(), lineage_id, bytes(document["wrapped"]))
    except CorruptCiphertext as exc:
        raise CorruptCiphertext("the data key does not unwrap under this KEK") from exc


def decrypt_with_key_document(document: dict, lineage_id, blob: bytes) -> str:
    return _open(_dek_from_document(document, lineage_id), lineage_id, blob).decode("utf-8")


def decrypt_with_kek_only(lineage_id, blob: bytes) -> str:
    """What someone holding the KEK and a restored backup can do: ask the store, which no longer has the key."""
    with _client() as client:
        document = _collection(client).find_one({"_id": str(lineage_id)})
    if document is None:
        raise NoKey(f"the key store holds no key for lineage {lineage_id}")
    return decrypt_with_key_document(document, lineage_id, blob)


def ciphertext_from_copy(copy_text: bytes) -> bytes:
    """The designated column of a COPY ... TO STDOUT line of app.customer (the last column, bytea in hex)."""
    field = copy_text.rstrip(b"\n").split(b"\t")[-1]
    if not field.startswith(b"\\\\x"):
        raise ValueError("the last column is not a bytea in hex")
    return bytes.fromhex(field[3:].decode("ascii"))


# ------------------------------------------------------------------ keys, encryption, destruction

def _dek(lineage_id, create: bool = False) -> bytes | None:
    key = str(lineage_id)
    if key in _cache:
        return _cache[key]
    with _client() as client:
        document = _collection(client).find_one({"_id": key})
        if document is None:
            if not create:
                return None
            dek = os.urandom(32)
            _collection(client).insert_one({"_id": key, "wrapped": _seal(_kek(), lineage_id, dek), "created_at": datetime.now(UTC)})
            _cache[key] = dek
            return dek
    dek = _dek_from_document(document, lineage_id)
    _cache[key] = dek
    return dek


def ensure_key(conn, lineage_id) -> None:
    """Create the lineage's key (in the store, and the metadata row) unless it exists. Refuses a destroyed lineage."""
    row = conn.execute("SELECT destroyed_at FROM consent.lineage_key WHERE lineage_id = %s", (lineage_id,)).fetchone()
    if row is not None and row[0] is not None:
        raise NoKey(f"the key of lineage {lineage_id} was destroyed")
    _dek(lineage_id, create=True)
    conn.execute("INSERT INTO consent.lineage_key (lineage_id) VALUES (%s) ON CONFLICT DO NOTHING", (lineage_id,))


def encrypt(conn, lineage_id, plaintext: str) -> bytes:
    ensure_key(conn, lineage_id)
    return _seal(_dek(lineage_id), lineage_id, plaintext.encode("utf-8"))


def decrypt(conn, lineage_id, blob: bytes) -> str | None:
    """Plaintext, or None when the lineage's key is destroyed or absent (a clean failure, not an exception).
    Raises KekMissing without the KEK and CorruptCiphertext for a ciphertext that does not authenticate."""
    _kek()
    row = conn.execute("SELECT destroyed_at FROM consent.lineage_key WHERE lineage_id = %s", (lineage_id,)).fetchone()
    if row is None or row[0] is not None:
        _cache.pop(str(lineage_id), None)
        return None
    dek = _dek(lineage_id)
    if dek is None:
        return None
    return _open(dek, lineage_id, blob).decode("utf-8")


def destroy_key(lineage_id) -> str:
    """Delete the lineage's key from the store. Idempotent."""
    _cache.pop(str(lineage_id), None)
    with _client() as client:
        deleted = _collection(client).delete_one({"_id": str(lineage_id)}).deleted_count
    return "destroyed" if deleted else "no key"


def destroy_for_withdrawal(lineage_id) -> dict:
    """What the ingestion route calls after a withdrawal commits. Never raises."""
    try:
        return {"status": destroy_key(lineage_id)}
    except (PyMongoError, OSError) as exc:
        return {"status": "unavailable", "detail": f"the key store did not take the deletion: {exc}"}


def reconcile(conn) -> int:
    """Delete every key whose lineage PostgreSQL marks destroyed. Returns how many it deleted."""
    deleted = 0
    for (lineage,) in conn.execute("SELECT lineage_id FROM consent.lineage_key WHERE destroyed_at IS NOT NULL").fetchall():
        deleted += destroy_key(lineage) == "destroyed"
    return deleted


def main(argv: list[str]) -> int:
    command = argv[0] if argv else ""
    if command == "keygen":
        print(os.urandom(32).hex())
        return 0
    if command == "provision":
        provision(config.anchor_admin_uri(), config.key_database())
        print(f"key store provisioned: database {config.key_database()}, user key_service")
        return 0
    if command == "reconcile":
        import psycopg

        with psycopg.connect(config.superuser_dsn()) as conn:
            print(f"deleted {reconcile(conn)} key(s) of destroyed lineages")
        return 0
    print("usage: python -m adce.crypto.shred keygen | provision | reconcile", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
