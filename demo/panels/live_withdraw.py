"""A live withdrawal over HTTP, timed on the database clock, with a stale reader beside it.

    python demo/panels/live_withdraw.py            a fresh artefact with 20 transactions
    python demo/panels/live_withdraw.py --large    the large seed's heaviest active principal

One run (N = 1, not a distribution; the benchmark's distribution is in
bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/). A fresh artefact is ingested through the
running API and given governed rows. A REPEATABLE READ transaction, as
adce_app, reads them and stays open. The withdrawal is then sent to the
API; a new transaction reads again; the erasure worker runs for this one
task; the old transaction reads again; then it commits and reads once more.

The point the panel leads with: erased means no transaction *starting after
the deletion* can see the rows. An older open transaction still can, until
it ends (DECISIONS.md G2-11, amended 2026-11-21).

With --large (make seed-large first), nothing is ingested or written: the
withdrawal targets the pop-* principal whose ACTIVE, unchained, in-window
artefact covers the most transactions, so the erasure removes thousands of
rows. Each run consumes one such principal; make seed-large restores them.

The erasure pepper comes from ERASURE_PEPPER when set; otherwise a fixed
demonstration value, which is not a secret and is labelled as such.
Prints one JSON object.
"""

import json
import os
import sys
from datetime import datetime

import live_common as lc
import psycopg

from adce.db import config
from adce.lifecycle import worker

COUNT = "SELECT count(*), clock_timestamp() FROM app.txn WHERE lineage_id = %s"
TXNS = 20


def _new_read(lineage):
    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        conn.execute(f"SET LOCAL app.purpose = '{lc.PURPOSE}'")
        return conn.execute(COUNT, (lineage,)).fetchone()


def _physical(lineage):
    with psycopg.connect(config.superuser_dsn()) as conn:
        return conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage,)).fetchone()[0]


HEAVIEST = """
SELECT p.cm_handle, a.artefact_id::text, a.lineage_id::text, count(t.txn_id)
FROM consent.consent_artefact a
JOIN consent.data_principal p USING (principal_id)
JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id AND ap.purpose_code = %s
JOIN app.txn t ON t.lineage_id = a.lineage_id
WHERE p.cm_handle LIKE 'pop-%%' AND a.status = 'ACTIVE' AND a.supersedes_id IS NULL
  AND a.data_life_days >= 365
  AND clock_timestamp() BETWEEN a.consent_start AND a.consent_expiry
  AND NOT EXISTS (SELECT 1 FROM consent.consent_artefact s WHERE s.supersedes_id = a.artefact_id)
GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 1
"""


def heaviest():
    with psycopg.connect(config.superuser_dsn()) as conn:
        return conn.execute(HEAVIEST, (lc.PURPOSE,)).fetchone()


def main(large: bool = False) -> dict:
    cm_id, fiduciary, key = lc.consent_manager()
    if large:
        found = heaviest()
        if not found:
            return {"error": "no active large-seed principal left; run `make seed-large`"}
        who, artefact_id, lineage, written = found
    else:
        who = lc.handle("withdraw")
        doc = lc.artefact(cm_id, fiduciary, who)
        status, body = lc.http("POST", "/v1/artefacts", lc.signed_bytes(doc, key))
        if status != 201:
            return {"error": f"ingestion returned {status}: {body}"}
        lineage, artefact_id, written = body["lineageId"], doc["artefactId"], TXNS
        lc.governed_rows(lineage, artefact_id, who, TXNS)
    steps = []

    def step(actor, what, rows, at=None):
        steps.append({"actor": actor, "what": what, "rows": rows, "at": at.isoformat() if at else None})

    old = psycopg.connect(config.app_dsn(), autocommit=True)
    try:
        old.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        old.execute(f"SET LOCAL app.purpose = '{lc.PURPOSE}'")
        n, t = old.execute(COUNT, (lineage,)).fetchone()
        step("old transaction (REPEATABLE READ, opened before the withdrawal)", "first read; fixes its snapshot", n, t)

        status, wd = lc.http("POST", f"/v1/artefacts/{artefact_id}/withdraw",
                             lc.signed_bytes(lc.withdrawal(cm_id, who, artefact_id), key))
        if status != 202:
            return {"error": f"withdrawal returned {status}: {wd}"}
        excluded = datetime.fromisoformat(wd["excludedAt"])
        step("API", f"withdrawal committed (HTTP {status}); excludedAt", None, excluded)

        n, t = _new_read(lineage)
        l1 = (t - excluded).total_seconds()
        step("new transaction", "read after the withdrawal commit", n, t)
        n, t = old.execute(COUNT, (lineage,)).fetchone()
        step("old transaction", "read after the withdrawal commit", n, t)

        pepper = os.environ.get("ERASURE_PEPPER") or "demo-pepper-not-a-secret"
        done = worker.run_once(pepper=pepper, only=[wd["erasureTaskId"]])
        with psycopg.connect(config.superuser_dsn()) as su:
            completed = su.execute("SELECT completed_at FROM consent.erasure_task WHERE task_id = %s",
                                   (wd["erasureTaskId"],)).fetchone()[0]
        erased = sum(done[0].rows.values()) if done else 0
        step("erasure worker (adce_lifecycle)", f"deleted {erased} rows and committed", None, completed)

        n_new, t_new = _new_read(lineage)
        step("new transaction", "read after the erasure commit", n_new, t_new)
        stale, t_stale = old.execute(COUNT, (lineage,)).fetchone()
        step("old transaction", "read after the erasure commit", stale, t_stale)
        physical = _physical(lineage)
        step("superuser (no row-level security)", "rows left in app.txn for this lineage", physical)

        old.execute("COMMIT")
        old.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        old.execute(f"SET LOCAL app.purpose = '{lc.PURPOSE}'")
        n, t = old.execute(COUNT, (lineage,)).fetchone()
        old.execute("COMMIT")
        step("same connection, new transaction", "read after the old transaction ended", n, t)
    finally:
        old.close()

    return {
        "artefact": artefact_id, "lineage": lineage, "principal": who, "rows_written": written,
        "source": "large seed" if large else "fresh artefact",
        "pepper_from_environment": bool(os.environ.get("ERASURE_PEPPER")),
        "steps": steps,
        "headline": {"stale_rows_after_erasure": stale, "new_rows_after_erasure": n_new,
                     "physical_rows_after_erasure": physical},
        "this_run": {"L1_exclusion_s": l1, "L3a_erasure_s": (completed - excluded).total_seconds(), "N": 1},
    }


if __name__ == "__main__":
    print(json.dumps(main(large="--large" in sys.argv[1:]), default=str))
