"""Part A, step 1 and 2: the audit chain on the demo page's every path, and the live strip over it.

A freshly seeded database verifies VALID by every route the page and `make verify` use. Ingesting and
withdrawing grow the chain by exactly their events and leave it VALID. The tamper demonstration reports
BROKEN at the right entry on its rolled-back copy and leaves the live chain untouched.

The throwaway Consent Managers of test_ingestion.py are used; their module teardown rewinds the chain
to where it was, so the seeded database ends as it began.
"""

import json
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg

from adce.audit import chain
from adce.db import config
from tests.integration.test_ingestion import artefact
from tests.integration.test_lifecycle_erasure import PEPPER, lineages, rows_left, visible, withdraw  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "demo" / "ui"
PANELS = ROOT / "demo" / "panels"
for p in (str(UI), str(PANELS)):
    if p not in sys.path:
        sys.path.insert(0, p)
import dbtools
import live_audit

from adce.lifecycle import worker


def _events(conn=None):
    own = conn is None
    conn = conn or psycopg.connect(config.superuser_dsn())
    try:
        return conn.execute("SELECT count(*) FROM consent.consent_event").fetchone()[0]
    finally:
        if own:
            conn.close()


# ------------------------------------------------------------------ a clean database

def test_a_clean_database_verifies_valid_by_every_route(client, app_conn):
    total = _events()
    direct = chain.verify(app_conn)
    assert direct["valid"] is True and direct["entriesChecked"] == total

    http = client.post("/v1/audit/verify").json()
    assert http["valid"] is True and http["entriesChecked"] == total

    cli = subprocess.run([sys.executable, "-m", "adce.audit.chain", "verify"], cwd=ROOT, capture_output=True, text=True, check=False)
    assert cli.returncode == 0 and json.loads(cli.stdout)["valid"] is True

    state = dbtools.live_state()
    assert state["chainValid"] is True and state["entriesChecked"] == total and state["auditEntries"] == total
    # the page's strip says the chain's status and the anchors' status apart
    assert "chainValid" in state and "status" in state["anchors"]


def test_the_head_the_trigger_keeps_is_the_head_the_walk_finds(owner_conn, app_conn):
    stored = owner_conn.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
    walked = chain.verify(app_conn)
    assert (walked["latestHash"], walked["latestEventId"]) == tuple(stored)


# ------------------------------------------------------------------ ingest and withdraw

def test_ingest_and_withdraw_grow_the_chain_and_it_stays_valid(client, world, lineages, app_conn):  # noqa: F811
    make, ingest = lineages
    before_state = dbtools.live_state()
    before = chain.verify(app_conn)
    app_conn.rollback()
    assert before["valid"]

    target = ingest(client, make(handle=f"ingest-test-{uuid.uuid4().hex[:8]}@cm", n_txn=6))
    after_ingest = dbtools.live_state()
    assert after_ingest["chainValid"] is True
    assert after_ingest["auditEntries"] == before_state["auditEntries"] + 1
    assert after_ingest["entriesChecked"] == before["entriesChecked"] + 1
    assert after_ingest["artefacts"] == before_state["artefacts"] + 1
    assert after_ingest["principals"]["total"] == before_state["principals"]["total"] + 1
    assert after_ingest["principals"]["ACTIVE"] == before_state["principals"]["ACTIVE"] + 1
    assert after_ingest["rows"]["app.txn"] == before_state["rows"]["app.txn"] + 6
    assert after_ingest["latestHash"] != before["latestHash"]

    assert visible("LOAN_ASSESSMENT", target["lineage"]) == 6
    response = withdraw(client, world, target, target["handle"])
    after_withdraw = dbtools.live_state()
    assert after_withdraw["chainValid"] is True
    assert after_withdraw["auditEntries"] > after_ingest["auditEntries"]
    assert after_withdraw["principals"]["WITHDRAWN"] == after_ingest["principals"]["WITHDRAWN"] + 1
    assert after_withdraw["principals"]["ACTIVE"] == after_ingest["principals"]["ACTIVE"] - 1
    assert visible("LOAN_ASSESSMENT", target["lineage"]) == 0  # excluded at commit

    worker.run_once(pepper=PEPPER, only=[response["erasureTaskId"]])
    after_erasure = dbtools.live_state()
    assert rows_left(target["lineage"])["txn"] == 0
    assert after_erasure["rows"]["app.txn"] == before_state["rows"]["app.txn"]  # the rows fell
    assert after_erasure["chainValid"] is True
    assert after_erasure["auditEntries"] >= after_withdraw["auditEntries"]
    assert after_erasure["entriesChecked"] == after_erasure["auditEntries"]
    # erasure replaced the handle with a pseudonym the module teardown would not match; name it so it does
    with psycopg.connect(config.superuser_dsn()) as su:
        su.execute("UPDATE consent.data_principal SET cm_handle = 'ingest-test-cleanup-' || principal_id::text"
                   " WHERE principal_id = (SELECT principal_id FROM consent.consent_artefact WHERE artefact_id = %s)",
                   (target["artefact"],))
        su.commit()


# ------------------------------------------------------------------ the tamper demonstration

def test_tampering_breaks_the_copy_at_the_right_entry_and_the_live_chain_stays_valid(app_conn):
    live_before = chain.verify(app_conn)
    app_conn.rollback()
    total = live_before["entriesChecked"]
    edit = live_audit._tampered(recompute=False)
    assert edit["rolled_back"] is True and edit["result"]["valid"] is False
    assert edit["result"]["firstBadEventId"] == edit["edited_event_id"]
    assert edit["result"]["entriesChecked"] == edit["position"] - 1
    assert edit["of"] == total

    rehashed = live_audit._tampered(recompute=True)
    assert rehashed["result"]["valid"] is False
    assert rehashed["result"]["firstBadEventId"] == rehashed["next_event_id"]  # the entry after the edited one

    # nothing was committed: the live chain, the strip and the head are what they were
    live_after = chain.verify(app_conn)
    assert live_after == live_before
    assert dbtools.live_state()["chainValid"] is True


def test_the_audit_panel_script_reports_valid_before_and_after_and_broken_only_on_copies(anchor_env):
    result = live_audit.main()
    assert result["verify"]["valid"] is True and result["after_rollback"]["valid"] is True
    assert result["verify"]["entriesChecked"] == result["after_rollback"]["entriesChecked"]
    assert result["edit"]["result"]["valid"] is False and result["edit"]["rolled_back"] is True
    assert result["edit_and_rehash"]["rolled_back"] is True
    # with anchors (a test store): the chain alone calls a rewrite and a cut tail VALID, the anchors call both BROKEN
    assert result["anchoring"]["available"] is True
    assert result["rewrite_from_edit"]["result"]["valid"] is True and result["rewrite_from_edit"]["anchored"]["valid"] is False
    assert result["cut_tail"]["result"]["valid"] is True and result["cut_tail"]["anchored"]["valid"] is False
    with psycopg.connect(config.app_dsn()) as conn:
        assert chain.verify(conn)["valid"] is True


def test_a_page_with_only_the_public_key_verifies_anchors_but_signs_none(anchor_env, tmp_path):
    """The container stack's page server: no private key, so no anchor is written and none is claimed."""
    from adce.audit import anchor

    anchor._private_path(tmp_path).unlink()
    empty = live_audit.main()["anchoring"]
    assert empty["available"] is False and "no anchor has been written yet" in empty["detail"]
    assert anchor.read_anchors(anchor_env["reader"], anchor_env["db"]) == []

    anchor.anchor_now("withdrawal", private_key=anchor_env["key"], writer_uri=anchor_env["writer"], database=anchor_env["db"])
    result = live_audit.main()
    assert result["anchoring"]["available"] is True and result["anchoring"]["count"] == 1
    assert result["cut_tail"]["anchored"]["valid"] is False
    assert dbtools.live_state()["anchors"]["status"] == "ok"


def test_a_chain_rewound_while_anchors_survive_is_reported_by_the_anchors_and_the_strip_shows_both(client, world, anchor_env):
    """The one way the live state can show a failure on a database nobody edited: the log was rewound
    (as a restore, or the teardown of an ingestion test, does) while signed anchors taken after the
    rewound entries survive. The chain alone is still VALID; the anchors say CHAIN_SHORTER_THAN_ANCHOR;
    the strip reports the two apart, so neither is mistaken for the other. Uses a test anchor store."""
    from adce.audit import anchor
    from tests.integration.test_ingestion import ingest

    with psycopg.connect(config.superuser_dsn(), autocommit=True) as su:
        head = su.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
        last_event = su.execute("SELECT max(event_id) FROM consent.consent_event").fetchone()[0]
    ingest(client, world, artefact(world))
    anchor.anchor_now("timer", private_key=anchor_env["key"], writer_uri=anchor_env["writer"], database=anchor_env["db"])
    grown = dbtools.live_state()
    assert grown["chainValid"] is True and grown["anchors"]["status"] == "ok" and grown["anchors"]["anchored"] is True
    try:
        with psycopg.connect(config.superuser_dsn()) as su, su.transaction():
            su.execute("DELETE FROM consent.consent_event WHERE event_id > %s", (last_event,))
            su.execute("UPDATE consent.audit_chain_head SET hash = %s, event_id = %s", head)
        rewound = dbtools.live_state()
        assert rewound["chainValid"] is True and rewound["entriesChecked"] == grown["entriesChecked"] - 1
        assert rewound["anchors"]["status"] == "FAILED"
        assert rewound["anchors"]["failure"] == "CHAIN_SHORTER_THAN_ANCHOR"
    finally:
        pass  # the module teardown of test_ingestion.py removes the artefact left behind


def test_the_live_chain_view_and_the_tampered_blocks_say_what_the_verifier_sees(app_conn):
    live = dbtools.live_chain(5)
    assert live["valid"] is True and live["failure"] is None and len(live["blocks"]) == 5
    positions = [b["position"] for b in live["blocks"]]
    assert positions == list(range(live["entries"] - 4, live["entries"] + 1))
    # each block links to the one before it
    for earlier, later in zip(live["blocks"], live["blocks"][1:], strict=False):
        assert later["prev_hash"] == earlier["hash"]

    edit = live_audit._tampered(recompute=False)
    edited = next(b for b in edit["blocks"] if b["edited"])
    assert edited["recomputed"] != edited["hash"] and edited["event_id"] == edit["edited_event_id"]
    assert all(b["link_ok"] for b in edit["blocks"])  # an edit alone leaves the links in place

    rehashed = live_audit._tampered(recompute=True)
    edited = next(b for b in rehashed["blocks"] if b["edited"])
    assert edited["recomputed"] == edited["hash"]  # its own hash was recomputed, so it matches itself
    after = next(b for b in rehashed["blocks"] if b["event_id"] == rehashed["next_event_id"])
    assert after["link_ok"] is False  # the entry after it no longer links to it
    assert chain.verify(app_conn)["valid"] is True  # both were rolled back
