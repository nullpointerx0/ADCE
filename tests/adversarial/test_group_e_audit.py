"""Group E (TESTING.md): what the audit chain's verification detects, and what it cannot.

Every tampering runs as adce_owner, the only role that may edit the log
(invariant 6), inside a transaction that always rolls back, and the verifier
reads inside that same transaction. E3 and E4 are expected to pass
verification: they show the limit of a hash chain on its own, which is why
the head is exported for anchoring outside the database.
"""

import pytest

from adce.audit import chain

ORDER = """
WITH RECURSIVE walk AS (
  SELECT event_id, hash, 1 AS n FROM consent.consent_event WHERE prev_hash = repeat('0', 64)
  UNION ALL
  SELECT e.event_id, e.hash, w.n + 1 FROM consent.consent_event e JOIN walk w ON e.prev_hash = w.hash
) SELECT event_id FROM walk ORDER BY n
"""


@pytest.fixture
def tamper(owner_conn):
    with owner_conn.transaction(force_rollback=True):
        order = [r[0] for r in owner_conn.execute(ORDER).fetchall()]
        assert len(order) >= 10, "run `make seed`"
        yield owner_conn, order


def _recompute(conn, event_id):
    fields = conn.execute(
        "SELECT prev_hash, artefact_id::text, event_type::text, actor, payload::text,"
        " to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US')"
        " FROM consent.consent_event WHERE event_id = %s", (event_id,)).fetchone()
    return chain.entry_hash(*fields)


def test_seeded_chain_verifies(app_conn):
    result = chain.verify(app_conn)
    total = app_conn.execute("SELECT count(*) FROM consent.consent_event").fetchone()[0]
    assert result["valid"] and result["entriesChecked"] == total


@pytest.mark.attack("E1")
def test_e1_edited_entry_is_found_exactly(tamper):
    conn, order = tamper
    target = order[len(order) // 3]
    conn.execute("UPDATE consent.consent_event SET actor = actor || ' (edited)' WHERE event_id = %s",
                 (target,))
    result = chain.verify(conn)
    assert result["valid"] is False
    assert result["firstBadEventId"] == target
    assert result["entriesChecked"] == order.index(target)


@pytest.mark.attack("E1")
def test_e1_edited_event_type_is_found_exactly(tamper):
    conn, order = tamper
    target = order[len(order) // 2]
    conn.execute("UPDATE consent.consent_event SET event_type ="
                 " CASE WHEN event_type = 'GRANTED' THEN 'WITHDRAWN' ELSE 'GRANTED' END::consent.event_type"
                 " WHERE event_id = %s", (target,))
    assert chain.verify(conn)["firstBadEventId"] == target


@pytest.mark.attack("E2")
def test_e2_edit_with_its_hash_recomputed_fails_at_the_next_entry(tamper):
    conn, order = tamper
    i = len(order) // 3
    target, following = order[i], order[i + 1]
    conn.execute("UPDATE consent.consent_event SET actor = actor || ' (edited)' WHERE event_id = %s",
                 (target,))
    conn.execute("UPDATE consent.consent_event SET hash = %s WHERE event_id = %s",
                 (_recompute(conn, target), target))
    result = chain.verify(conn)
    assert result["valid"] is False
    assert result["firstBadEventId"] == following
    assert result["entriesChecked"] == i + 1


@pytest.mark.attack("E3")
def test_e3_whole_chain_recomputed_after_an_edit_passes(tamper):
    """The limit: an owner who rewrites every hash from the edit onward is not detected internally."""
    conn, order = tamper
    i = len(order) // 3
    conn.execute("UPDATE consent.consent_event SET actor = actor || ' (edited)' WHERE event_id = %s",
                 (order[i],))
    for position in range(i, len(order)):
        new = _recompute(conn, order[position])
        conn.execute("UPDATE consent.consent_event SET hash = %s WHERE event_id = %s", (new, order[position]))
        if position + 1 < len(order):
            conn.execute("UPDATE consent.consent_event SET prev_hash = %s WHERE event_id = %s",
                         (new, order[position + 1]))
    result = chain.verify(conn)
    assert result["valid"] is True and result["entriesChecked"] == len(order)


@pytest.mark.attack("E3")
def test_e3_but_the_exported_head_changes(tamper, app_conn):
    """An anchored head exposes E3: the recomputed chain ends in a different hash."""
    conn, order = tamper
    anchored = chain.head(app_conn)["latestHash"]
    conn.execute("UPDATE consent.consent_event SET actor = actor || ' (edited)' WHERE event_id = %s",
                 (order[-1],))
    conn.execute("UPDATE consent.consent_event SET hash = %s WHERE event_id = %s",
                 (_recompute(conn, order[-1]), order[-1]))
    after = chain.head(conn)
    assert after["valid"] and after["latestHash"] != anchored


@pytest.mark.attack("E4")
def test_e4_truncated_tail_passes(tamper, app_conn):
    """The other limit: deleting the last entries leaves a shorter, valid chain."""
    conn, order = tamper
    anchored = chain.head(app_conn)
    conn.execute("DELETE FROM consent.consent_event WHERE event_id = ANY(%s)", (order[-3:],))
    result = chain.verify(conn)
    assert result["valid"] is True and result["entriesChecked"] == len(order) - 3
    assert result["latestHash"] != anchored["latestHash"]  # an anchored head would expose it


def test_unreached_entry_reported_when_a_link_is_broken(tamper):
    conn, order = tamper
    target = order[len(order) // 2]
    conn.execute("UPDATE consent.consent_event SET prev_hash = repeat('f', 64) WHERE event_id = %s",
                 (target,))
    result = chain.verify(conn)
    assert result["valid"] is False and result["firstBadEventId"] == target
