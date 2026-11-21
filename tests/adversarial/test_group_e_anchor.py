"""Group E, anchored (TESTING.md): what the audit anchors add to the hash chain, and what they do not.

The chain alone cannot detect a truncated tail (E4) or a chain recomputed
from an edit onward (E3). Anchors record (chain position, head hash), signed
with a key held outside PostgreSQL, in an append-only MongoDB collection that
the application can only insert into. These tests show the two limits are
closed up to the last anchor, and pin down what stays open after it.

Every tampering runs as adce_owner inside a transaction that always rolls
back (the `tamper` fixture of test_group_e_audit); the anchors live in a test
database of the anchor store and are emptied before each test.
"""

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from pymongo import MongoClient
from pymongo.errors import OperationFailure

from adce.audit import anchor, chain
from tests.adversarial.test_group_e_audit import _recompute, tamper  # noqa: F401  (fixture)


def _publish(store, key, conn, position, head_hash=None, reason="timer"):
    hashes = chain.hashes_in_order(conn)
    doc = anchor.make_anchor(position, head_hash or hashes[position - 1], reason, key)
    anchor.publish(doc, store["writer"], store["db"])


def _verify(store, conn, key):
    found = anchor.read_anchors(store["reader"], store["db"])
    return anchor.verify_anchored(conn, found, key.public_key())


def _rewrite_from(conn, order, i):
    """E3: edit entry i and recompute every hash from there on."""
    conn.execute("UPDATE consent.consent_event SET actor = actor || ' (edited)' WHERE event_id = %s",
                 (order[i],))
    for position in range(i, len(order)):
        new = _recompute(conn, order[position])
        conn.execute("UPDATE consent.consent_event SET hash = %s WHERE event_id = %s", (new, order[position]))
        if position + 1 < len(order):
            conn.execute("UPDATE consent.consent_event SET prev_hash = %s WHERE event_id = %s",
                         (new, order[position + 1]))


def _other_key():
    return ec.generate_private_key(ec.SECP256R1())


# ---------------------------------------------------------------- the store's credentials

@pytest.mark.attack("E6")
def test_e6_the_writer_can_insert_and_do_nothing_else(anchors):
    client = MongoClient(anchors["writer"], serverSelectionTimeoutMS=3000)
    with client:
        coll = client[anchors["db"]].anchors
        coll.insert_one({"probe": 1})
        for attempt in (
            lambda: coll.update_one({}, {"$set": {"probe": 2}}),
            lambda: coll.replace_one({}, {"probe": 3}),
            lambda: coll.delete_one({}),
            lambda: coll.delete_many({}),
            lambda: coll.find_one({}),
            lambda: coll.drop(),
            lambda: coll.count_documents({}),
            lambda: coll.create_index("probe"),
            lambda: client[anchors["db"]].other.insert_one({"probe": 4}),
        ):
            with pytest.raises(OperationFailure) as refused:
                attempt()
            assert refused.value.code == 13  # Unauthorized
        # listDatabases is open to every user but lists only what the user may use: the one database.
        assert [d["name"] for d in client.admin.command("listDatabases")["databases"]] == [anchors["db"]]


@pytest.mark.attack("E6")
def test_e6_the_reader_can_read_and_cannot_write(anchors):
    with MongoClient(anchors["admin"]) as admin:
        admin[anchors["db"]].anchors.insert_one({"probe": 1})
    with MongoClient(anchors["reader"], serverSelectionTimeoutMS=3000) as client:
        coll = client[anchors["db"]].anchors
        assert coll.count_documents({}) == 1
        for attempt in (lambda: coll.insert_one({"probe": 2}), lambda: coll.delete_one({}),
                        lambda: coll.update_one({}, {"$set": {"probe": 9}})):
            with pytest.raises(OperationFailure) as refused:
                attempt()
            assert refused.value.code == 13


# ---------------------------------------------------------------- what anchors detect

def test_a_fresh_anchor_verifies(app_conn, anchors, anchor_key):
    result = anchor.anchor_now("timer", conn=app_conn, private_key=anchor_key,
                               writer_uri=anchors["writer"], database=anchors["db"])
    assert result["status"] == "anchored"
    verdict = _verify(anchors, app_conn, anchor_key)
    assert verdict["valid"] is True and verdict["anchored"] is True
    assert verdict["anchorsChecked"] == 1 and verdict["entriesAfterLastAnchor"] == 0
    assert verdict["lastAnchor"]["chainPosition"] == result["chainPosition"]


@pytest.mark.attack("E7")
def test_e7_a_cut_tail_up_to_the_last_anchor_is_detected(tamper, anchors, anchor_key):  # noqa: F811
    """E4 passed chain verification alone. With the head anchored it does not."""
    conn, order = tamper
    n = len(order)
    _publish(anchors, anchor_key, conn, n)
    conn.execute("DELETE FROM consent.consent_event WHERE event_id = ANY(%s)", (order[-3:],))
    assert chain.verify(conn)["valid"] is True            # the chain alone: still passes
    verdict = _verify(anchors, conn, anchor_key)
    assert verdict["valid"] is False
    assert verdict["failure"] == "CHAIN_SHORTER_THAN_ANCHOR"
    assert verdict["firstFailingAnchor"]["chainPosition"] == n
    assert verdict["chain"]["entriesChecked"] == n - 3


@pytest.mark.attack("E8")
def test_e8_a_chain_rewritten_with_hashes_recomputed_is_broken_against_an_anchor(
        tamper, anchors, anchor_key):  # noqa: F811
    conn, order = tamper
    n = len(order)
    _publish(anchors, anchor_key, conn, n)
    _rewrite_from(conn, order, n // 3)
    assert chain.verify(conn)["valid"] is True            # the chain alone: still passes
    verdict = _verify(anchors, conn, anchor_key)
    assert verdict["valid"] is False
    assert verdict["failure"] == "ANCHOR_HASH_MISMATCH"
    assert verdict["firstFailingAnchor"]["chainPosition"] == n


@pytest.mark.attack("E8")
def test_e8_an_older_anchor_covers_an_edit_made_before_it(tamper, anchors, anchor_key):  # noqa: F811
    """The rewrite starts at position n//3 + 1; an anchor at n//2 is past it and mismatches."""
    conn, order = tamper
    n = len(order)
    _publish(anchors, anchor_key, conn, n // 2)
    _rewrite_from(conn, order, n // 3)
    verdict = _verify(anchors, conn, anchor_key)
    assert verdict["valid"] is False and verdict["failure"] == "ANCHOR_HASH_MISMATCH"
    assert verdict["firstFailingAnchor"]["chainPosition"] == n // 2


@pytest.mark.attack("E9")
def test_e9_an_edit_after_the_last_anchor_is_not_detected(tamper, anchors, anchor_key):  # noqa: F811
    """The stated limit: entries after the last anchor are covered by the chain alone."""
    conn, order = tamper
    n = len(order)
    _publish(anchors, anchor_key, conn, n - 5)
    _rewrite_from(conn, order, n - 3)
    verdict = _verify(anchors, conn, anchor_key)
    assert verdict["valid"] is True and verdict["anchored"] is True
    assert verdict["entriesAfterLastAnchor"] == 5


@pytest.mark.attack("E9")
def test_e9_a_cut_after_the_last_anchor_is_not_detected(tamper, anchors, anchor_key):  # noqa: F811
    conn, order = tamper
    n = len(order)
    _publish(anchors, anchor_key, conn, n - 5)
    conn.execute("DELETE FROM consent.consent_event WHERE event_id = ANY(%s)", (order[-3:],))
    verdict = _verify(anchors, conn, anchor_key)
    assert verdict["valid"] is True and verdict["entriesAfterLastAnchor"] == 2


@pytest.mark.attack("E10")
def test_e10_an_anchor_signed_with_another_key_is_rejected_and_hides_nothing(
        tamper, anchors, anchor_key):  # noqa: F811
    """An attacker with the writer credential but not the key adds an anchor for the rewritten chain."""
    conn, order = tamper
    n = len(order)
    _publish(anchors, anchor_key, conn, n)
    _rewrite_from(conn, order, n // 3)
    forged = anchor.make_anchor(n, chain.hashes_in_order(conn)[n - 1], "timer", _other_key())
    anchor.publish(forged, anchors["writer"], anchors["db"])
    verdict = _verify(anchors, conn, anchor_key)
    assert verdict["valid"] is False and verdict["failure"] == "ANCHOR_HASH_MISMATCH"
    assert verdict["rejectedAnchors"] == 1 and verdict["anchorsChecked"] == 1


@pytest.mark.attack("E10")
def test_e10_forged_anchors_alone_do_not_count_as_protection(app_conn, anchors, anchor_key):
    forged = anchor.make_anchor(3, chain.hashes_in_order(app_conn)[2], "timer", _other_key())
    anchor.publish(forged, anchors["writer"], anchors["db"])
    verdict = _verify(anchors, app_conn, anchor_key)
    assert verdict["anchored"] is False and verdict["anchorsChecked"] == 0 and verdict["rejectedAnchors"] == 1


@pytest.mark.attack("E10")
def test_e10_an_anchor_edited_in_the_store_fails_its_signature(app_conn, anchors, anchor_key):
    anchor.anchor_now("timer", conn=app_conn, private_key=anchor_key,
                      writer_uri=anchors["writer"], database=anchors["db"])
    with MongoClient(anchors["admin"]) as admin:
        admin[anchors["db"]].anchors.update_one({}, {"$set": {"payload.headHash": "f" * 64}})
    verdict = _verify(anchors, app_conn, anchor_key)
    assert verdict["anchored"] is False and verdict["rejectedAnchors"] == 1


@pytest.mark.attack("E10")
def test_e10_two_signed_anchors_for_one_position_with_different_hashes_are_broken(
        app_conn, anchors, anchor_key):
    """Only someone holding both the writer credential and the key can produce this."""
    hashes = chain.hashes_in_order(app_conn)
    for head in (hashes[4], "f" * 64):
        anchor.publish(anchor.make_anchor(5, head, "timer", anchor_key), anchors["writer"], anchors["db"])
    verdict = _verify(anchors, app_conn, anchor_key)
    assert verdict["valid"] is False and verdict["failure"] == "CONFLICTING_ANCHORS"


# ---------------------------------------------------------------- anchoring itself

def test_a_chain_that_does_not_verify_is_not_anchored(tamper, anchors, anchor_key):  # noqa: F811
    conn, order = tamper
    conn.execute("UPDATE consent.consent_event SET actor = actor || ' (edited)' WHERE event_id = %s",
                 (order[len(order) // 2],))
    result = anchor.anchor_now("timer", conn=conn, private_key=anchor_key,
                               writer_uri=anchors["writer"], database=anchors["db"])
    assert result["status"] == "refused"
    assert anchor.read_anchors(anchors["reader"], anchors["db"]) == []


def test_an_unreachable_store_is_reported_not_raised(app_conn, anchor_key):
    result = anchor.anchor_now("withdrawal", conn=app_conn, private_key=anchor_key,
                               writer_uri="mongodb://anchor_writer:x@127.0.0.1:1/?authSource=x",
                               database="x", timeout_ms=300)
    assert result["status"] == "unavailable"


def test_a_missing_signing_key_is_reported_not_raised(app_conn, anchors, tmp_path, monkeypatch):
    monkeypatch.setenv("ANCHOR_KEY_DIR", str(tmp_path))      # an empty directory
    result = anchor.anchor_now("timer", conn=app_conn, writer_uri=anchors["writer"], database=anchors["db"])
    assert result["status"] == "unavailable" and "key" in result["detail"]


def test_the_timer_anchors_only_when_the_head_moved(app_conn, anchors, anchor_key):
    anchorer = anchor.Anchorer(private_key=anchor_key, writer_uri=anchors["writer"], database=anchors["db"])
    assert anchorer.tick(app_conn)["status"] == "anchored"
    assert anchorer.tick(app_conn)["status"] == "unchanged"
    assert len(anchor.read_anchors(anchors["reader"], anchors["db"])) == 1


def test_the_signature_names_the_key_and_covers_the_payload(app_conn, anchors, anchor_key):
    anchor.anchor_now("timer", conn=app_conn, private_key=anchor_key,
                      writer_uri=anchors["writer"], database=anchors["db"])
    (doc,) = anchor.read_anchors(anchors["reader"], anchors["db"])
    assert doc["keyId"] == anchor.key_id(anchor_key.public_key())
    assert set(doc["payload"]) == {"v", "chainPosition", "headHash", "anchoredAt", "reason"}
    assert anchor.signature_valid(doc, anchor_key.public_key())
    doc["payload"]["chainPosition"] += 1
    assert not anchor.signature_valid(doc, anchor_key.public_key())
