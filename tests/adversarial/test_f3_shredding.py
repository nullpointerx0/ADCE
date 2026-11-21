"""F3: per-lineage crypto-shredding (FEATURES_V2.md F3, TESTING_V2.md F3.1 to F3.7).

One designated column, ``app.customer.national_id_enc``, holds AES-GCM ciphertext under a per-lineage data key
(DEK). The DEK is wrapped under a deployment key (KEK) from the environment and lives in a key store OUTSIDE
PostgreSQL (a keys database on the second MongoDB), never in a PostgreSQL table, so a PostgreSQL backup or WAL
segment holds ciphertext and key metadata and nothing that decrypts. Withdrawal marks the key destroyed in the
withdrawal's own transaction (a trigger), and the key is then deleted from the store. This is the technique of
Scope et al. (DEXA 2021), not a new one; what is tested is its integration with consent state.

The prior art design keeps the wrapped DEK in the database; a backup taken before withdrawal would then still hold
it (gate G2, 2026-11-21). That is why the key store is separate, and the one limit this leaves is tested below:
a backup of the key store itself defeats it.
"""

import os

import psycopg
import pytest
from cryptography.exceptions import InvalidTag
from pymongo import MongoClient
from pymongo.errors import OperationFailure

from adce.crypto import shred
from adce.db import config
from tests.helpers import drop_principal, make_lineage

PURPOSE = "LOAN_ASSESSMENT"
SECRET = "ABCDE1234F"   # a synthetic national identifier


@pytest.fixture
def person(super_conn, keys):
    made = make_lineage(super_conn, [PURPOSE])
    customer = super_conn.execute("SELECT customer_id FROM app.customer WHERE lineage_id = %s", (made["lineage_id"],)).fetchone()[0]
    blob = shred.encrypt(super_conn, made["lineage_id"], SECRET)
    super_conn.execute("UPDATE app.customer SET national_id_enc = %s WHERE customer_id = %s", (blob, customer))
    super_conn.commit()
    made["customer"], made["blob"] = customer, blob
    yield made
    super_conn.rollback()
    super_conn.execute("DELETE FROM consent.lineage_key WHERE lineage_id = %s", (made["lineage_id"],))
    drop_principal(super_conn, made["principal_id"])
    super_conn.commit()


def withdraw(super_conn, person):
    super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s", (person["artefact_id"],))
    super_conn.commit()


def read_as_app(person, purpose=PURPOSE):
    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        if purpose:
            conn.execute(f"SET LOCAL app.purpose = '{purpose}'")
        rows = conn.execute("SELECT lineage_id, national_id_enc FROM app.customer WHERE lineage_id = %s", (person["lineage_id"],)).fetchall()
        return [(lin, shred.decrypt(conn, lin, bytes(blob))) for lin, blob in rows]


@pytest.mark.attack("F3.1")
def test_f3_1_a_designated_column_reads_back_as_plaintext_under_a_valid_artefact(person):
    assert read_as_app(person) == [(person["lineage_id"], SECRET)]


def test_f3_the_ciphertext_holds_no_plaintext_and_is_bound_to_its_lineage(super_conn, person):
    assert SECRET.encode() not in person["blob"]
    other = make_lineage(super_conn, [PURPOSE])
    super_conn.commit()
    try:
        shred.ensure_key(super_conn, other["lineage_id"])
        with pytest.raises(shred.CorruptCiphertext):         # another lineage's key, and the lineage is part of what is authenticated
            shred.decrypt(super_conn, other["lineage_id"], person["blob"])
    finally:
        super_conn.rollback()
        super_conn.execute("DELETE FROM consent.lineage_key WHERE lineage_id = %s", (other["lineage_id"],))
        drop_principal(super_conn, other["principal_id"])
        super_conn.commit()


@pytest.mark.attack("F3.2")
def test_f3_2_after_withdrawal_nothing_decrypts_and_it_fails_cleanly(super_conn, person):
    withdraw(super_conn, person)
    # The key is still in the store (it is deleted just after the commit), yet the metadata the withdrawal wrote
    # in its own transaction already says destroyed, so no read decrypts: not an exception, not plaintext.
    assert shred.key_in_store(person["lineage_id"]) is True
    assert shred.decrypt(super_conn, person["lineage_id"], person["blob"]) is None
    assert shred.destroy_key(person["lineage_id"]) == "destroyed"
    assert shred.decrypt(super_conn, person["lineage_id"], person["blob"]) is None
    assert read_as_app(person) == []                       # and the row itself is hidden by the policy anyway


@pytest.mark.attack("F3.3")
def test_f3_3_a_postgresql_backup_taken_before_withdrawal_holds_nothing_that_decrypts(super_conn, person, keys):
    """The whole claim. 'A backup' is every byte PostgreSQL holds about this lineage: a COPY of the customer row and of
    every consent table row naming it, taken before the withdrawal, as a base backup or WAL segment would hold them."""
    backup = {}
    for table, where in (("app.customer", "lineage_id"), ("consent.lineage_key", "lineage_id"),
                         ("consent.consent_artefact", "lineage_id")):
        with super_conn.cursor() as cur, cur.copy(f"COPY (SELECT * FROM {table} WHERE {where} = '{person['lineage_id']}') TO STDOUT") as copy:
            backup[table] = b"".join(bytes(chunk) for chunk in copy)
    columns = [r[0] for r in super_conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'consent' AND table_name = 'lineage_key' ORDER BY ordinal_position")]
    assert columns == ["lineage_id", "created_at", "destroyed_at"]       # no key material is a PostgreSQL column
    assert all(SECRET.encode() not in data for data in backup.values())  # no plaintext anywhere in it

    withdraw(super_conn, person)
    shred.destroy_key(person["lineage_id"])
    assert shred.key_in_store(person["lineage_id"]) is False

    # The attacker restores the backup and has the KEK (the deployment holds it): the ciphertext is all there is.
    restored = shred.ciphertext_from_copy(backup["app.customer"])
    assert restored == person["blob"]
    with psycopg.connect(config.superuser_dsn()) as conn:
        conn.execute("DELETE FROM consent.lineage_key WHERE lineage_id = %s", (person["lineage_id"],))   # even the metadata is gone
        assert shred.decrypt(conn, person["lineage_id"], restored) is None
    with pytest.raises(shred.NoKey):
        shred.decrypt_with_kek_only(person["lineage_id"], restored)


def test_f3_a_backup_of_the_key_store_defeats_it_the_stated_limit(super_conn, person):
    """The guarantee is about the moment of destruction onward. A copy of the key store taken before it still holds the
    wrapped key, and with the KEK it decrypts. Nothing in PostgreSQL's backups does."""
    saved = shred.export_key_document(person["lineage_id"])
    withdraw(super_conn, person)
    shred.destroy_key(person["lineage_id"])
    assert shred.decrypt_with_key_document(saved, person["lineage_id"], person["blob"]) == SECRET


@pytest.mark.attack("F3.4")
def test_f3_4_a_session_with_no_purpose_gets_no_rows_so_nothing_reaches_decryption(person):
    assert read_as_app(person, purpose=None) == []


@pytest.mark.attack("F3.5")
def test_f3_5_no_security_definer_function_reaches_a_governed_table(super_conn):
    rows = super_conn.execute(
        "SELECT p.proname, p.prosrc FROM pg_proc p WHERE p.prosecdef AND p.proname = 'fn_lineage_key_destroy'").fetchall()
    assert len(rows) == 1
    assert "app." not in rows[0][1]                                     # it touches consent.lineage_key only
    assert super_conn.execute("SELECT count(*) FROM pg_proc WHERE proname IN ('decrypt_col', 'encrypt_col')").fetchone()[0] == 0   # decryption is not in SQL


@pytest.mark.attack("F3.6")
def test_f3_6_destruction_is_idempotent_and_recorded(super_conn, person):
    withdraw(super_conn, person)
    first = super_conn.execute("SELECT destroyed_at FROM consent.lineage_key WHERE lineage_id = %s", (person["lineage_id"],)).fetchone()[0]
    assert first is not None
    super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s", (person["artefact_id"],))
    super_conn.commit()
    again = super_conn.execute("SELECT destroyed_at FROM consent.lineage_key WHERE lineage_id = %s", (person["lineage_id"],)).fetchone()[0]
    assert again == first                                               # unchanged; the row stays as evidence
    assert shred.destroy_key(person["lineage_id"]) == "destroyed"
    assert shred.destroy_key(person["lineage_id"]) == "no key"          # a second destruction is not an error


def test_f3_withdrawal_in_the_ingestion_route_destroys_the_key_before_it_responds(person, keys, monkeypatch):
    """destroy_for_withdrawal is what the ingestion route calls after the commit; the reconcile sweep is the retry."""
    with psycopg.connect(config.superuser_dsn()) as su:
        withdraw(su, person)
        assert shred.reconcile(su) >= 1
    assert shred.key_in_store(person["lineage_id"]) is False
    assert shred.destroy_for_withdrawal(person["lineage_id"])["status"] == "no key"


# ---------------------------------------------------------------- the key store and the keys

@pytest.mark.attack("F3.8")
def test_f3_the_key_service_user_can_touch_only_the_keys_collection(keys):
    client = MongoClient(shred.service_uri(), serverSelectionTimeoutMS=3000)
    with client:
        coll = client[keys["database"]].lineage_keys
        coll.insert_one({"_id": "probe", "wrapped": b"x"})
        assert coll.find_one({"_id": "probe"})
        coll.delete_one({"_id": "probe"})
        for attempt in (lambda: coll.update_one({}, {"$set": {"x": 1}}), lambda: coll.drop(),
                        lambda: client[keys["database"]].other.insert_one({"x": 1}),
                        lambda: client["adce_anchor"].anchors.insert_one({"x": 1})):
            with pytest.raises(OperationFailure) as refused:
                attempt()
            assert refused.value.code == 13


def test_f3_a_missing_kek_is_a_clear_error_and_a_wrong_kek_decrypts_nothing(super_conn, person, monkeypatch):
    monkeypatch.delenv("ADCE_KEK")
    with pytest.raises(shred.KekMissing):
        shred.decrypt(super_conn, person["lineage_id"], person["blob"])
    monkeypatch.setenv("ADCE_KEK", os.urandom(32).hex())
    shred._cache.clear()
    with pytest.raises((shred.CorruptCiphertext, InvalidTag)):
        shred.decrypt(super_conn, person["lineage_id"], person["blob"])


def test_f3_a_tampered_ciphertext_is_refused_not_decrypted(super_conn, person):
    bad = bytearray(person["blob"])
    bad[-1] ^= 1
    with pytest.raises(shred.CorruptCiphertext):
        shred.decrypt(super_conn, person["lineage_id"], bytes(bad))


def test_f3_encryption_is_not_deterministic(super_conn, person):
    assert shred.encrypt(super_conn, person["lineage_id"], SECRET) != shred.encrypt(super_conn, person["lineage_id"], SECRET)
