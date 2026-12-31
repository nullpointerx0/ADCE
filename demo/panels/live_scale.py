"""The population at a glance: who is in each consent state, and what each purpose sees.

    python demo/panels/live_scale.py

Works on either seed; it is meant for the large one (make seed-large).

The population counts are read as the bootstrap superuser, which row-level
security does not filter: they are the ground truth, what exists. The
visible counts are then the same statement, SELECT count(*) FROM app.txn,
run as adce_app under each declared purpose, each in its own transaction.
The elapsed time beside each count is one run of that one statement, timed
on the client: a single run, not a benchmark (the benchmark is in
bench/evidence/). Prints one JSON object.
"""

import json
import time

import psycopg

from adce.db import config

# A principal's state is its lineage's current artefact: the one nothing
# supersedes. The categories are display only.
STATES = """
WITH current AS (
  SELECT a.*, EXISTS (SELECT 1 FROM consent.consent_artefact o
                      WHERE o.lineage_id = a.lineage_id AND o.artefact_id <> a.artefact_id) AS chained
  FROM consent.consent_artefact a
  WHERE NOT EXISTS (SELECT 1 FROM consent.consent_artefact s WHERE s.supersedes_id = a.artefact_id)
)
SELECT state, count(*) FROM (
  SELECT CASE
    WHEN c.artefact_id IS NULL THEN 'no artefact'
    WHEN c.status = 'WITHDRAWN' THEN 'withdrawn'
    WHEN c.status <> 'ACTIVE' THEN lower(c.status::text)
    WHEN clock_timestamp() >= c.consent_expiry THEN 'expired'
    WHEN c.data_life_days < 365 THEN 'active, short data life'
    WHEN c.chained THEN 'active, superseded chain'
    ELSE 'active' END AS state
  FROM consent.data_principal p LEFT JOIN current c USING (principal_id)
) s GROUP BY state ORDER BY count(*) DESC
"""

TOTALS = """
SELECT (SELECT count(*) FROM consent.data_principal),
       (SELECT count(*) FROM consent.consent_artefact),
       (SELECT count(*) FROM app.customer), (SELECT count(*) FROM app.account),
       (SELECT count(*) FROM app.txn), (SELECT count(*) FROM app.loan_application),
       (SELECT count(*) FROM consent.data_principal WHERE cm_handle LIKE 'pop-%'),
       pg_database_size(current_database())
"""

COUNT = "SELECT count(*) FROM app.txn"
PURPOSES = ["LOAN_ASSESSMENT", "CROSS_SELL", "FRAUD_MONITORING", "NOT_A_PURPOSE", None]


def visible(purpose):
    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        if purpose:  # from the fixed list above, never from a request
            conn.execute(f"SET LOCAL app.purpose = '{purpose}'")
        started = time.perf_counter()
        n = conn.execute(COUNT).fetchone()[0]
        return n, (time.perf_counter() - started) * 1000


def main() -> dict:
    with psycopg.connect(config.superuser_dsn()) as conn:
        states = conn.execute(STATES).fetchall()
        (principals, artefacts, customers, accounts, txns, loans, large,
         size) = conn.execute(TOTALS).fetchone()
    rows = []
    for purpose in PURPOSES:
        n, ms = visible(purpose)
        rows.append({"purpose": purpose or "(none declared)", "visible": n, "exist": txns,
                     "elapsed_ms": round(ms, 1)})
    return {
        "seed": "large" if large else "default",
        "totals": {"principals": principals, "artefacts": artefacts, "customer": customers,
                   "account": accounts, "txn": txns, "loan_application": loans,
                   "database_mb": round(size / 1_048_576)},
        "states": [{"state": s, "principals": n} for s, n in states],
        "purposes": rows,
        "timing_note": "single run, not a benchmark",
    }


if __name__ == "__main__":
    print(json.dumps(main(), default=str))
