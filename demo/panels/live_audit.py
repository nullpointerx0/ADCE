"""The audit chain, live: verify it, then tamper with it in a transaction that rolls back.

    python demo/panels/live_audit.py

1. Verify the whole chain over HTTP, POST /v1/audit/verify on the running
   API, and export its head, GET /v1/audit/head.
2. As adce_owner, the only role that may edit the log, inside a transaction
   that always rolls back: change one entry's actor and verify inside that
   transaction. Verification fails at exactly that entry.
3. In the same kind of transaction, change the entry and recompute its own
   hash: verification now fails at the following entry.
4. After both rollbacks, verify again over HTTP: the chain is intact,
   because nothing was committed.

Steps 2 and 3 run adce.audit.chain (the code behind the route) in-process,
inside the owner's transaction: an uncommitted edit is invisible to the
API's own connection, which is the point of rolling it back.

5. If the anchor store is up and the anchor key exists, the head is anchored
   first (unless it already is), and two more rolled-back tamperings are shown
   against the chain alone and against the anchors: a chain recomputed from
   an edit onward (TESTING.md E3, E8) and the last three entries deleted (E4,
   E7). The chain alone calls both VALID; the anchored verifier calls both
   BROKEN. What the anchors do not cover (entries after the last anchor; an
   attacker who controls the database, the anchor store and the key) is
   stated with the result, not hidden. Prints one JSON object.
"""

import json

import live_common as lc
import psycopg

from adce.audit import anchor, chain
from adce.db import config

ORDER = """
WITH RECURSIVE walk AS (
  SELECT event_id, hash, 1 AS n FROM consent.consent_event WHERE prev_hash = repeat('0', 64)
  UNION ALL
  SELECT e.event_id, e.hash, w.n + 1 FROM consent.consent_event e JOIN walk w ON e.prev_hash = w.hash
) SELECT event_id FROM walk ORDER BY n
"""


def _tampered(recompute: bool, anchors=None, public=None, mode: str = "edit") -> dict:
    with psycopg.connect(config.owner_dsn()) as conn, conn.transaction(force_rollback=True):
        order = [r[0] for r in conn.execute(ORDER).fetchall()]
        position = len(order) // 2
        target = order[position]
        before = conn.execute("SELECT event_type::text, actor FROM consent.consent_event"
                              " WHERE event_id = %s", (target,)).fetchone()
        if mode == "cut":
            conn.execute("DELETE FROM consent.consent_event WHERE event_id = ANY(%s)", (order[-3:],))
            return {"edited_event_id": None, "position": len(order) - 2, "of": len(order),
                    "edit": "the last three entries deleted", "next_event_id": None,
                    "result": chain.verify(conn),
                    "anchored": anchor.verify_anchored(conn, anchors, public) if anchors is not None else None,
                    "rolled_back": True}
        conn.execute("UPDATE consent.consent_event SET actor = actor || ' (edited)' WHERE event_id = %s",
                     (target,))
        if mode == "rewrite":
            # Every hash from the edit onward recomputed, each link repointed (TESTING.md E3).
            for i in range(position, len(order)):
                fields = conn.execute(
                    "SELECT prev_hash, artefact_id::text, event_type::text, actor, payload::text,"
                    " to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US')"
                    " FROM consent.consent_event WHERE event_id = %s", (order[i],)).fetchone()
                new = chain.entry_hash(*fields)
                conn.execute("UPDATE consent.consent_event SET hash = %s WHERE event_id = %s", (new, order[i]))
                if i + 1 < len(order):
                    conn.execute("UPDATE consent.consent_event SET prev_hash = %s WHERE event_id = %s",
                                 (new, order[i + 1]))
        if recompute:
            fields = conn.execute(
                "SELECT prev_hash, artefact_id::text, event_type::text, actor, payload::text,"
                " to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US')"
                " FROM consent.consent_event WHERE event_id = %s", (target,)).fetchone()
            conn.execute("UPDATE consent.consent_event SET hash = %s WHERE event_id = %s",
                         (chain.entry_hash(*fields), target))
        result = chain.verify(conn)
        anchored = anchor.verify_anchored(conn, anchors, public) if anchors is not None else None
        blocks = _blocks(conn, order, position)
    what = (f"actor {before[1]!r} of a {before[0]} event, suffixed ' (edited)'"
            + ("; its own hash recomputed" if recompute else "")
            + ("; every hash from there on recomputed" if mode == "rewrite" else ""))
    return {"edited_event_id": target, "position": position + 1, "of": len(order), "edit": what,
            "next_event_id": order[position + 1] if position + 1 < len(order) else None,
            "result": result, "anchored": anchored, "blocks": blocks, "rolled_back": True}


def _blocks(conn, order, position, span=2):
    """The entries around the edited one, as the chain stands inside the (rolled-back) transaction: what each
    stores, what its contents hash to now, and whether its prev_hash is the stored hash of the entry before it."""
    out, previous = [], None
    for i in range(max(0, position - span), min(len(order), position + span + 1)):
        event_id, event_type, prev_hash, stored, *fields = conn.execute(
            "SELECT event_id, event_type::text, prev_hash, hash, artefact_id::text, event_type::text, actor, payload::text,"
            " to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US')"
            " FROM consent.consent_event WHERE event_id = %s", (order[i],)).fetchone()
        recomputed = chain.entry_hash(prev_hash, *fields)
        out.append({"position": i + 1, "event_id": event_id, "event_type": event_type, "prev_hash": prev_hash, "hash": stored,
                    "recomputed": recomputed, "edited": i == position, "link_ok": previous is None or prev_hash == previous})
        previous = stored
    return out


class RouteMissing(Exception):
    pass


def _http(method, path):
    status, body = lc.http(method, path)
    if status == 404:
        raise RouteMissing(path)
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError(f"{method} {path} returned {status}: {body}")
    return body


def _verify_and_head():
    """Over HTTP; in-process, and said so, if the running API image predates the routes."""
    try:
        return _http("POST", "/v1/audit/verify"), _http("GET", "/v1/audit/head"), f"HTTP {lc.API}"
    except (RouteMissing, OSError):
        with psycopg.connect(config.app_dsn()) as conn:
            return (chain.verify(conn), chain.head(conn),
                    "in-process: the running API image predates /v1/audit (rebuild with make up)")


# In the container stack the page server has the anchor public key only (docker/compose.demo.yml).
VERIFY_ONLY = {"status": "not done here",
               "detail": "this page holds only the public key; the API anchors the head at each withdrawal"}


def _can_sign() -> bool:
    return anchor._private_path(anchor.key_dir()).is_file()


def _anchor_state() -> dict:
    """Anchor the head unless it already is, then read what the store holds. Never raises."""
    try:
        public = anchor.load_public_key()
        with psycopg.connect(config.app_dsn()) as conn:
            now = anchor.verify_configured(conn)
            if now.get("status") == "unavailable":
                return {"available": False, "detail": now["detail"]}
            outcome = {"status": "already anchored"}
            if not (now.get("anchored") and now.get("entriesAfterLastAnchor") == 0):
                outcome = anchor.anchor_now("timer", conn=conn) if _can_sign() else dict(VERIFY_ONLY)
            found = anchor.read_anchors(config.anchor_reader_uri(), config.anchor_database())
        if not found and outcome["status"] == VERIFY_ONLY["status"]:
            # Judging a tampered copy against no anchors would call it VALID and look like a check.
            return {"available": False, "detail": f"no anchor has been written yet; {VERIFY_ONLY['detail']}"}
        return {"available": True, "outcome": outcome, "anchors": found, "public": public,
                "count": len(found)}
    except (anchor.AnchorKeyMissing, anchor.AnchorStoreUnavailable) as exc:
        return {"available": False, "detail": str(exc)}


def main() -> dict:
    first, head, via = _verify_and_head()
    state = _anchor_state()
    anchors, public = (state["anchors"], state["public"]) if state["available"] else (None, None)
    edit = _tampered(recompute=False, anchors=anchors, public=public)
    edit_and_rehash = _tampered(recompute=True, anchors=anchors, public=public)
    rewrite = (_tampered(recompute=False, anchors=anchors, public=public, mode="rewrite")
               if anchors is not None else None)
    cut = _tampered(recompute=False, anchors=anchors, public=public, mode="cut") if anchors is not None else None
    after, _, _ = _verify_and_head()
    shown = ({k: v for k, v in state.items() if k not in ("anchors", "public")}
             if state["available"] else state)
    return {"verify": first, "head": head, "edit": edit, "edit_and_rehash": edit_and_rehash,
            "rewrite_from_edit": rewrite, "cut_tail": cut, "anchoring": shown,
            "after_rollback": after, "via": {"verify": via, "tamper": "in-process, rolled back"},
            "limits": ("The chain detects an edited or deleted entry at that entry. By itself it does not detect"
                       " a full rewrite from the edit onward or a cut tail; the anchors do, up to the last anchor."
                       " Entries added after the last anchor are covered by the chain alone, and an attacker"
                       " who controls the database, the anchor store and the signing key can forge both.")}


if __name__ == "__main__":
    print(json.dumps(main(), default=str))
