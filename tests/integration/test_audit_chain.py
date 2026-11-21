"""The audit log is a hash chain from its first entry (migration 023, FIXES.md item 7).

Verification over HTTP and the group E attacks arrive with M5; these tests
check what the trigger guarantees: each entry's hash is the sha256 of the
canonical serialisation, each chains onto its predecessor, and concurrent
inserts never fork the chain. A sequential test could not fail the last way,
so it uses threads.
"""

import threading

import psycopg
import pytest

from adce.db import config

CANONICAL = """
encode(sha256(convert_to(prev_hash || chr(30) || artefact_id::text || chr(30) || event_type::text
  || chr(30) || actor || chr(30) || payload::text || chr(30)
  || to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'), 'UTF8')), 'hex')
"""


@pytest.fixture
def clean_log(owner_conn):
    """Remove the entries a test appends and move the head back. The seed's
    own events (written by ingestion) stay untouched."""
    owner_conn.rollback()
    last = owner_conn.execute("SELECT coalesce(max(event_id), 0) FROM consent.consent_event").fetchone()[0]
    head = owner_conn.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
    owner_conn.commit()
    yield head
    owner_conn.rollback()
    owner_conn.execute("DELETE FROM consent.consent_event WHERE event_id > %s", (last,))
    owner_conn.execute("UPDATE consent.audit_chain_head SET hash = %s, event_id = %s", head)
    owner_conn.commit()


def _walk(conn) -> list:
    """Follow the prev_hash links from genesis; return the hashes in chain order."""
    by_prev = dict(conn.execute("SELECT prev_hash, hash FROM consent.consent_event").fetchall())
    order, current = [], "0" * 64
    while current in by_prev:
        current = by_prev[current]
        order.append(current)
    return order


def test_fifty_concurrent_inserts_form_one_unbroken_chain(owner_conn, clean_log):
    artefact = owner_conn.execute("SELECT artefact_id FROM consent.consent_artefact LIMIT 1").fetchone()[0]
    owner_conn.commit()
    errors = []

    def insert(n):
        try:
            with psycopg.connect(config.ingest_dsn()) as conn:
                conn.execute(
                    "INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload)"
                    " VALUES (%s, 'GRANTED', 'test', %s::jsonb)", (artefact, f'{{"n": {n}}}'))
        except Exception as exc:  # noqa: BLE001  collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=insert, args=(n,)) for n in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    total = owner_conn.execute("SELECT count(*) FROM consent.consent_event").fetchone()[0]
    chain = _walk(owner_conn)
    assert len(chain) == total  # one chain through every entry, old and new: no fork, no gap
    head = owner_conn.execute("SELECT hash FROM consent.audit_chain_head").fetchone()[0]
    assert head == chain[-1]
    mismatched = owner_conn.execute(
        f"SELECT count(*) FROM consent.consent_event WHERE hash <> {CANONICAL}").fetchone()[0]
    assert mismatched == 0


def test_a_supplied_hash_is_overridden(owner_conn, clean_log):
    artefact = owner_conn.execute("SELECT artefact_id FROM consent.consent_artefact LIMIT 1").fetchone()[0]
    owner_conn.execute(
        "INSERT INTO consent.consent_event (artefact_id, event_type, actor, prev_hash, hash)"
        " VALUES (%s, 'GRANTED', 'test', repeat('a', 64), repeat('b', 64))", (artefact,))
    prev, stored = owner_conn.execute(
        "SELECT prev_hash, hash FROM consent.consent_event ORDER BY event_id DESC LIMIT 1").fetchone()
    assert prev == clean_log[0] and stored != "b" * 64
    owner_conn.commit()


def test_inserting_roles_cannot_read_or_change_the_log(ingest_conn, lifecycle_conn):
    for conn in (ingest_conn, lifecycle_conn):
        for statement in ("SELECT count(*) FROM consent.consent_event",
                          "UPDATE consent.consent_event SET actor = 'x'",
                          "DELETE FROM consent.consent_event",
                          "UPDATE consent.audit_chain_head SET hash = repeat('1', 64)"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
            conn.rollback()
