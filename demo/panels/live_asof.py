"""F5 live: a withdrawal, then two past instants judged by the enforcement predicate.

    python demo/panels/live_asof.py

A fresh artefact is ingested through the running API and given governed rows. An instant is noted, the artefact is
withdrawn over HTTP, and a second instant is noted. Then, as ``adce_auditor`` with ``app.as_of`` set, the same query is
run as of each instant: authorised before the withdrawal (the rows), refused after it (none). The application role is
tried with the same setting, and ignores it (``adce_app``'s policies have no as-of branch). The answers come from the
enforcement predicate over the history of artefact state, not from a reconstruction.

Instants are whole seconds, so the run waits about a second and a half between steps. One run, N = 1.
Nothing here edits src, migrations or tests.
"""

import json
import time

import live_common as lc
import psycopg

from adce.api import replay
from adce.db import config

COUNT = "SELECT count(*) FROM app.txn WHERE lineage_id = %s"
TXNS = 6


def _epoch(conn):
    return int(conn.execute("SELECT floor(extract(epoch FROM clock_timestamp()))").fetchone()[0])


def _as(role_dsn, lineage, as_of=None):
    with psycopg.connect(role_dsn) as conn, conn.transaction():
        conn.execute(f"SET LOCAL app.purpose = '{lc.PURPOSE}'")
        if as_of is not None:
            conn.execute(f"SET LOCAL app.as_of = '{as_of}'")
        return conn.execute(COUNT, (lineage,)).fetchone()[0]


def main() -> dict:
    cm_id, fiduciary, key = lc.consent_manager()
    who = lc.handle("asof")
    doc = lc.artefact(cm_id, fiduciary, who)
    status, body = lc.http("POST", "/v1/artefacts", lc.signed_bytes(doc, key))
    if status != 201:
        return {"error": f"ingestion returned {status}: {body}"}
    lineage, artefact_id = body["lineageId"], doc["artefactId"]
    lc.governed_rows(lineage, artefact_id, who, TXNS)
    steps = []

    def step(actor, what, rows=None, note=""):
        steps.append({"actor": actor, "what": what, "rows": rows, "note": note})

    with psycopg.connect(config.superuser_dsn(), autocommit=True) as su:
        time.sleep(1.4)
        before = _epoch(su)
        time.sleep(1.4)
        status, wd = lc.http("POST", f"/v1/artefacts/{artefact_id}/withdraw",
                             lc.signed_bytes(lc.withdrawal(cm_id, who, artefact_id), key))
        if status != 202:
            return {"error": f"withdrawal returned {status}: {wd}"}
        time.sleep(1.4)
        after = _epoch(su)
    step("API", f"withdrawal committed (HTTP {status}), between the two instants", None,
         f"instant 1 = {before}, instant 2 = {after} (epoch seconds)")
    step("auditor, as of instant 1", "the same query, evaluated at the instant before the withdrawal", _as(config.auditor_dsn(), lineage, before),
         "authorised then: the policy found an ACTIVE version of the artefact, with the purpose, at that instant")
    step("auditor, as of instant 2", "the same query, evaluated at the instant after the withdrawal", _as(config.auditor_dsn(), lineage, after),
         "refused then: the version in force was WITHDRAWN")
    step("application role, with app.as_of = instant 1", "the same query", _as(config.app_dsn(), lineage, before),
         "the setting does nothing for adce_app: its policies have no as-of branch, so the withdrawn rows stay hidden")
    step("application role, no setting", "the same query", _as(config.app_dsn(), lineage), "the current state")
    verdicts = {name: replay.replay(lineage, lc.PURPOSE, "BANK_TRANSACTIONS", at) for name, at in (("before", before), ("after", after))}
    return {"lineage": lineage, "artefact": artefact_id, "principal": who, "rows_written": TXNS,
            "instants": {"before": before, "after": after}, "steps": steps, "replay": verdicts,
            "limits": ("Instants are whole seconds. The history starts at migration 030, and an artefact that had already left ACTIVE "
                       "before then has no earlier version, so an earlier instant is refused, never guessed. Erased rows cannot be judged: "
                       "there is nothing left to evaluate the policy against. The setting is not logged when adce_app sets it, because "
                       "PostgreSQL has no hook on SET; it is simply inert, and a replay request made as another role is recorded.")}


if __name__ == "__main__":
    print(json.dumps(main(), default=str))
