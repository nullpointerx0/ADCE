"""Audit chain verification (M5): walk consent.consent_event and recompute every hash.

    python -m adce.audit.chain verify     JSON, exit 0 if valid, 1 if not
    python -m adce.audit.chain head

The chain's order is the order inserts took the trigger's lock, followed by
prev_hash links from the genesis entry (64 zeros), not event_id order
(migration 023). Each entry's hash is recomputed here, in Python, from the
canonical serialisation of DATA_MODEL.md section 8:

    prev_hash RS artefact_id RS event_type RS actor RS payload RS occurred_at

PostgreSQL supplies the field texts (payload as jsonb text, occurred_at in
UTC as YYYY-MM-DD"T"HH24:MI:SS.US), exactly as the trigger serialises them;
the hashing and the walk are independent of the trigger's code.

Reads as adce_app, which may SELECT the log and nothing more. What a hash
chain cannot detect, by itself: a chain recomputed from an edit onward, and
a truncated tail (TESTING.md E3, E4). That is why the head is exported, to be
anchored outside the database.
"""

import hashlib
import json
import sys
from datetime import UTC, datetime

import psycopg

from adce.db import config

GENESIS = "0" * 64
RS = chr(30)

ENTRIES = """
SELECT event_id, prev_hash, hash, artefact_id::text, event_type::text, actor, payload::text,
       to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US')
FROM consent.consent_event
"""


def entry_hash(prev_hash, artefact_id, event_type, actor, payload, occurred_at) -> str:
    text = RS.join([prev_hash, artefact_id, event_type, actor, payload, occurred_at])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def verify(conn: psycopg.Connection) -> dict:
    rows = conn.execute(ENTRIES).fetchall()
    by_prev = {r[1]: r for r in rows}
    checked, expected_prev, latest = 0, GENESIS, None
    while expected_prev in by_prev:
        event_id, prev_hash, stored, *fields = by_prev.pop(expected_prev)
        recomputed = entry_hash(prev_hash, *fields)
        if recomputed != stored:
            return {"entriesChecked": checked, "valid": False, "firstBadEventId": event_id,
                    "reason": "hash does not match the entry's contents",
                    "expectedHash": recomputed, "actualHash": stored}
        checked += 1
        latest = (event_id, stored)
        expected_prev = stored
    if by_prev:
        # Entries the walk never reached: the chain broke before them. The first
        # bad entry is the one that should have followed the last good one.
        # The first bad entry starts the unreached segment: nothing unreached
        # links to it.
        unreached = {r[2] for r in by_prev.values()}
        starts = [r for r in by_prev.values() if r[1] not in unreached] or list(by_prev.values())
        orphan = min(starts, key=lambda r: r[0])
        return {"entriesChecked": checked, "valid": False, "firstBadEventId": orphan[0],
                "reason": "the entry does not link to the end of the valid chain: its prev_hash is"
                          " not the hash of the last valid entry",
                "expectedPrevHash": expected_prev, "actualPrevHash": orphan[1],
                "unreachedEntries": len(by_prev)}
    return {"entriesChecked": checked, "valid": True,
            "latestEventId": latest[0] if latest else None,
            "latestHash": latest[1] if latest else GENESIS}


def head(conn: psycopg.Connection) -> dict:
    result = verify(conn)
    return {"latestEventId": result.get("latestEventId"), "latestHash": result.get("latestHash"),
            "valid": result["valid"], "generatedAt": datetime.now(UTC).isoformat(timespec="seconds")}


def main(argv: list[str]) -> int:
    command = argv[0] if argv else "verify"
    with psycopg.connect(config.app_dsn()) as conn:
        result = verify(conn) if command == "verify" else head(conn)
    print(json.dumps(result, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
