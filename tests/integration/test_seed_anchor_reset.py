"""The seed restarts the audit chain, so it also empties the anchor store (the one legitimate reset).

Without this, every reload would read as a cut tail: the anchors would record positions the new,
shorter chain does not reach. The reset uses the store's admin credential, which is why the stated
limit "controls the anchor store" includes that credential.
"""

from adce.audit import anchor, chain
from adce.seed import generate


def test_reloading_the_seed_empties_the_anchor_store(app_conn, anchors, anchor_key, monkeypatch):
    monkeypatch.setenv("ANCHOR_DATABASE", anchors["db"])
    monkeypatch.setenv("ANCHOR_ADMIN_URI", anchors["admin"])
    anchor.anchor_now("timer", conn=app_conn, private_key=anchor_key, writer_uri=anchors["writer"],
                      database=anchors["db"])
    assert len(anchor.read_anchors(anchors["reader"], anchors["db"])) == 1
    generate.reset_anchors()
    assert anchor.read_anchors(anchors["reader"], anchors["db"]) == []
    # The writer can still insert into the recreated collection, and the head anchors again.
    result = anchor.anchor_now("timer", conn=app_conn, private_key=anchor_key, writer_uri=anchors["writer"],
                               database=anchors["db"])
    assert result["status"] == "anchored" and result["chainPosition"] == chain.verify(app_conn)["entriesChecked"]


def test_an_unreachable_store_does_not_stop_the_seed_but_says_so(monkeypatch, capsys):
    monkeypatch.setenv("ANCHOR_ADMIN_URI", "mongodb://anchor_admin:x@127.0.0.1:1/?authSource=admin")
    monkeypatch.setenv("ANCHOR_TIMEOUT_MS", "300")
    generate.reset_anchors()
    assert "anchor store was not reset" in capsys.readouterr().out
