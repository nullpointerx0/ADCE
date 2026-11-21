"""F1 live: two stale readers, one withdrawal, the bound, and the fence worker.

    python demo/live_stale.py

One run (N = 1, not a distribution; the measurements are in docs/evidence/*_f1/). A fresh artefact is
ingested through the running API and given governed rows. Two REPEATABLE READ sessions, as adce_app,
read them and stay open:

- reader A declares a bound of 2 seconds (``app.max_stale_seconds``);
- reader B raises its own bound to 3600 seconds, which a session is free to do.

The withdrawal is then sent to the API. Both readers read again at once (still inside the bound: the
limitation, shown), A reads again after its bound has passed (mechanism 1: nothing), B reads again
(its own raised bound: still served from the stale snapshot), and then the fence worker runs as
adce_fence with ``terminate`` (mechanism 2): B's connection is ended and a FENCED event is written
to the audit log. Nothing here edits src, migrations or tests.
"""

import json
import time
from datetime import datetime

import live_common as lc
import psycopg

from adce.db import config
from adce.lifecycle import fence_worker

COUNT = "SELECT count(*), clock_timestamp() FROM app.txn WHERE lineage_id = %s"
BOUND = 2
TXNS = 6


def _begin(bound: int) -> psycopg.Connection:
    conn = psycopg.connect(config.app_dsn(), autocommit=True)
    conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
    conn.execute(f"SET LOCAL app.purpose = '{lc.PURPOSE}'")
    conn.execute(f"SET LOCAL app.max_stale_seconds = '{bound}'")
    return conn


def main() -> dict:
    cm_id, fiduciary, key = lc.consent_manager()
    who = lc.handle("stale")
    doc = lc.artefact(cm_id, fiduciary, who)
    status, body = lc.http("POST", "/v1/artefacts", lc.signed_bytes(doc, key))
    if status != 201:
        return {"error": f"ingestion returned {status}: {body}"}
    lineage, artefact_id = body["lineageId"], doc["artefactId"]
    lc.governed_rows(lineage, artefact_id, who, TXNS)
    steps = []

    def step(actor, what, rows=None, note=""):
        steps.append({"actor": actor, "what": what, "rows": rows, "note": note,
                      "at": datetime.now().astimezone().isoformat(timespec="milliseconds")})

    a, b = _begin(BOUND), _begin(3600)
    try:
        started = time.monotonic()
        step(f"reader A (declares a {BOUND} s bound)", "first read; fixes its snapshot", a.execute(COUNT, (lineage,)).fetchone()[0])
        step("reader B (raises its own bound to 3600 s)", "first read; fixes its snapshot", b.execute(COUNT, (lineage,)).fetchone()[0])

        status, wd = lc.http("POST", f"/v1/artefacts/{artefact_id}/withdraw",
                             lc.signed_bytes(lc.withdrawal(cm_id, who, artefact_id), key))
        if status != 202:
            return {"error": f"withdrawal returned {status}: {wd}"}
        step("API", f"withdrawal committed (HTTP {status})")
        with psycopg.connect(config.superuser_dsn()) as su:
            fence_id = su.execute("SELECT fence_id FROM consent.withdrawal_fence WHERE artefact_id = %s",
                                  (artefact_id,)).fetchone()[0]

        step("reader A", "read at once, inside its bound", a.execute(COUNT, (lineage,)).fetchone()[0],
             "the limitation, kept: a stale snapshot still serves the rows inside the bound")
        step("reader B", "read at once", b.execute(COUNT, (lineage,)).fetchone()[0])
        time.sleep(max(0.0, BOUND + 0.4 - (time.monotonic() - started)))
        step("reader A", f"read after its {BOUND} s bound", a.execute(COUNT, (lineage,)).fetchone()[0],
             "mechanism 1: the predicate refuses a snapshot older than the bound")
        step("reader B", f"read after A's {BOUND} s bound", b.execute(COUNT, (lineage,)).fetchone()[0],
             "B raised its own bound: a session can, so mechanism 1 alone does not bound it")

        done = fence_worker.run_once(action="terminate", only=[fence_id])
        step("fence worker (adce_fence)", f"terminate: {done['sessions_actioned']} session(s) ended", None,
             f"{done['sessions_seen']} stale adce_app session(s) found; none of them is the fence worker")
        try:
            b.execute(COUNT, (lineage,))
            ended = False
            step("reader B", "read after the fence worker ran", None, "the connection is still open")
        except psycopg.Error as exc:
            ended = True
            step("reader B", "read after the fence worker ran", None, f"refused: {str(exc).splitlines()[0]}")
        with psycopg.connect(config.superuser_dsn()) as su:
            events = su.execute("SELECT count(*) FROM consent.consent_event WHERE event_type = 'FENCED'"
                                " AND payload->>'fenceId' = %s", (str(fence_id),)).fetchone()[0]
        step("audit log", f"{events} FENCED event(s) for this fence")
    finally:
        for conn in (a, b):
            try:
                conn.close()
            except psycopg.Error:
                pass
    return {"artefact": artefact_id, "principal": who, "rows_written": TXNS, "bound_s": BOUND, "steps": steps,
            "fence": {"id": fence_id, "seen": done["sessions_seen"], "actioned": done["sessions_actioned"],
                      "reader_b_ended": ended, "fenced_events": events},
            "limits": ("Mechanism 1 is declared per session and a session can raise its own bound; the worker does not "
                       "depend on the session. The default action, cancel, does not end a session idle in a "
                       "transaction; terminate does. The worker also ends adce_app sessions that are stale only "
                       "because an older transaction holds the oldest snapshot back.")}


if __name__ == "__main__":
    print(json.dumps(main(), default=str))
