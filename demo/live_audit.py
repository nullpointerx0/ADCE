"""The audit chain, live: verify it, then tamper with it in a transaction that rolls back.

    python demo/live_audit.py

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

What a chain alone cannot catch (TESTING.md E3, E4: a fully recomputed chain,
a truncated tail) is stated with the result, not hidden. Prints one JSON object.
"""

import json

import live_common as lc
import psycopg

from adce.audit import chain
from adce.db import config

ORDER = """
WITH RECURSIVE walk AS (
  SELECT event_id, hash, 1 AS n FROM consent.consent_event WHERE prev_hash = repeat('0', 64)
  UNION ALL
  SELECT e.event_id, e.hash, w.n + 1 FROM consent.consent_event e JOIN walk w ON e.prev_hash = w.hash
) SELECT event_id FROM walk ORDER BY n
"""


def _tampered(recompute: bool) -> dict:
    with psycopg.connect(config.owner_dsn()) as conn, conn.transaction(force_rollback=True):
        order = [r[0] for r in conn.execute(ORDER).fetchall()]
        position = len(order) // 2
        target = order[position]
        before = conn.execute("SELECT event_type::text, actor FROM consent.consent_event"
                              " WHERE event_id = %s", (target,)).fetchone()
        conn.execute("UPDATE consent.consent_event SET actor = actor || ' (edited)' WHERE event_id = %s",
                     (target,))
        if recompute:
            fields = conn.execute(
                "SELECT prev_hash, artefact_id::text, event_type::text, actor, payload::text,"
                " to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US')"
                " FROM consent.consent_event WHERE event_id = %s", (target,)).fetchone()
            conn.execute("UPDATE consent.consent_event SET hash = %s WHERE event_id = %s",
                         (chain.entry_hash(*fields), target))
        result = chain.verify(conn)
    return {"edited_event_id": target, "position": position + 1, "of": len(order),
            "edit": f"actor {before[1]!r} of a {before[0]} event, suffixed ' (edited)'"
                    + ("; its own hash recomputed" if recompute else ""),
            "next_event_id": order[position + 1] if position + 1 < len(order) else None,
            "result": result, "rolled_back": True}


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


def main() -> dict:
    first, head, via = _verify_and_head()
    edit = _tampered(recompute=False)
    edit_and_rehash = _tampered(recompute=True)
    after, _, _ = _verify_and_head()
    return {"verify": first, "head": head, "edit": edit, "edit_and_rehash": edit_and_rehash,
            "after_rollback": after, "via": {"verify": via, "tamper": "in-process, rolled back"},
            "limits": ("A hash chain alone does not detect a chain recomputed from the edit onward, or a"
                       " truncated tail (TESTING.md E3, E4). Comparing against a head exported earlier and"
                       " kept outside the database does.")}


if __name__ == "__main__":
    print(json.dumps(main(), default=str))
