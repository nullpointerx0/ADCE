# Flow: erasure after withdrawal has created a due task.
# Reads: pending tasks, artefact lineage and eligible rows in PostgreSQL.
# Writes: removes permitted rows, pseudonymises handles and records erasure outcomes.
# Security: the lifecycle role and row policies limit what can be erased.
# Demo: Withdraw consent, live.
"""The erasure worker (PRD FR4.3, FR4.5, FR4.6; DECISIONS.md D1 and D5).

A Python process connecting as ``adce_lifecycle``. It claims due erasure tasks
(``FOR UPDATE SKIP LOCKED``, so two workers never take one task) and erases
each in one transaction:

1. ``SET LOCAL adce.pepper`` from the worker's environment (``ERASURE_PEPPER``).
   The pepper is never stored in the database, never a default, never in a
   migration; it lives only in this transaction's settings, and
   ``log_statement`` stays ``none`` so the statement is not logged (D5).
2. Delete the lineage's governed rows, children before parents (txn,
   loan_application, account, customer). The role's erasable policies admit
   only rows no purpose can read, so the worker cannot erase live data
   whatever it asks for (attack D9). A parent that still has children in
   another lineage, whose consent has not ended, is kept rather than forced:
   it is counted as retained, and a later sweep deletes it once its children
   are gone. No orphan is ever created, because the foreign keys are NO ACTION.
3. For each deleted row, a digest over identifiers only,
   ``hmac(table:key:lineage, pepper, sha256)``, never over row contents (D5).
4. Replace the principal's handle with ``'erased:' || hmac(cm_handle, pepper)``.
   The principal comes from the task row, which adce_ingest wrote at
   withdrawal (gate decision G2-15).
5. One ERASED event with the digests and counts, and the task marked DONE.

Run ``python -m adce.lifecycle.worker`` (once) or ``--loop SECONDS``.
"""

import argparse
import logging
import os
import sys
import time
from dataclasses import dataclass

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from adce.db import config

log = logging.getLogger("adce.lifecycle.worker")

# Children before parents: the foreign keys between governed tables are NO ACTION.
ORDER = (("txn", "txn_id"), ("loan_application", "application_id"),
         ("account", "account_id"), ("customer", "customer_id"))


class PepperMissing(RuntimeError):
    """Signals that no erasure pepper was supplied. The worker refuses to erase without it."""
    pass  # noqa: PIE790 -- keep the original class body.


def pepper_from_environment() -> str:
    """Read ERASURE_PEPPER and return it, or raise PepperMissing if absent. It does not access either
    database."""
    pepper = os.environ.get("ERASURE_PEPPER", "")
    if not pepper:
        raise PepperMissing("ERASURE_PEPPER is not set; the worker will not erase without it (DECISIONS.md D5)")
    return pepper


@dataclass
class Erased:
    """Holds an erasure task result, per-table counts and retained-row information. This result object
    performs no database operation."""
    task_id: int
    artefact_id: str
    lineage_id: str
    rows: dict
    retained: int
    handle_rewritten: bool


def _erase_table(conn, table, key, lineage) -> tuple[list[str], int]:
    """Delete the lineage's erasable rows of one table. Returns the row digests
    and how many rows were kept because they still have live children."""
    digest = sql.SQL("encode(hmac({t} || ':' || {k}::text || ':' || lineage_id::text,"
                     " current_setting('adce.pepper'), 'sha256'), 'hex')").format(
        t=sql.Literal(table), k=sql.Identifier(key))
    try:
        with conn.transaction():  # a savepoint: a parent with live children fails the set delete
            rows = conn.execute(sql.SQL("DELETE FROM {} WHERE lineage_id = %s RETURNING {}").format(
                sql.Identifier("app", table), digest), (lineage,)).fetchall()
        return [r[0] for r in rows], 0
    except psycopg.errors.ForeignKeyViolation:
        pass
    keys = [r[0] for r in conn.execute(sql.SQL("SELECT {} FROM {} WHERE lineage_id = %s").format(
        sql.Identifier(key), sql.Identifier("app", table)), (lineage,))]
    digests, retained = [], 0
    for k in keys:
        try:
            with conn.transaction():
                row = conn.execute(sql.SQL("DELETE FROM {} WHERE {} = %s RETURNING {}").format(
                    sql.Identifier("app", table), sql.Identifier(key), digest), (k,)).fetchone()
            if row:
                digests.append(row[0])
        except psycopg.errors.ForeignKeyViolation:
            retained += 1
    return digests, retained


# Delete eligible rows and record the outcome in the same transaction as the task update.
def erase_task(conn, pepper: str, task_id: int, artefact_id, principal_id) -> Erased:
    """Take a PostgreSQL connection, pepper, task and artefact/principal IDs. Erase eligible rows,
    pseudonymise the handle and record completion in a transaction; return Erased. Database errors
    propagate."""
    with conn.transaction():
        # LOCAL limits this secret setting to the transaction, so it does not remain on the connection.
        conn.execute(sql.SQL("SET LOCAL adce.pepper = {}").format(sql.Literal(pepper)))
        lineage = conn.execute("SELECT lineage_id FROM consent.consent_artefact WHERE artefact_id = %s",
                               (artefact_id,)).fetchone()[0]
        rows, digests, retained = {}, {}, 0
        for table, key in ORDER:
            erased, kept = _erase_table(conn, table, key, lineage)
            rows[table], digests[table] = len(erased), erased
            retained += kept
        rewritten = False
        if principal_id is not None:
            rewritten = conn.execute(
                "UPDATE consent.data_principal"
                " SET cm_handle = 'erased:' || encode(hmac(cm_handle, current_setting('adce.pepper'), 'sha256'), 'hex')"
                " WHERE principal_id = %s AND cm_handle NOT LIKE 'erased:%%'", (principal_id,)).rowcount == 1
        conn.execute(
            "INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload)"
            " VALUES (%s, 'ERASED', 'erasure-worker', %s)",
            (artefact_id, Jsonb({"reason": "WITHDRAWAL", "taskId": task_id, "lineage": str(lineage),
                                 "rows": rows, "retained": retained, "rowDigests": digests,
                                 "handlePseudonymised": rewritten})))
        conn.execute("UPDATE consent.erasure_task SET status = 'DONE', completed_at = clock_timestamp(),"
                     " rows_erased = %s WHERE task_id = %s", (sum(rows.values()), task_id))
    return Erased(task_id, str(artefact_id), str(lineage), rows, retained, rewritten)


# SKIP LOCKED lets another worker take different due tasks without waiting on these rows.
def claim(conn, limit: int = 10, only: list[int] | None = None) -> list[tuple]:
    """Claim due tasks; ``only`` restricts the claim to those task ids.

    Viva: Take a connection, limit and optional task IDs. Mark due unlocked tasks RUNNING and return
    their IDs. SKIP LOCKED prevents two workers claiming the same locked task."""
    with conn.transaction():
        # Locked tasks are skipped so concurrent workers can claim different tasks.
        return conn.execute(
            "UPDATE consent.erasure_task SET status = 'RUNNING', started_at = clock_timestamp()"
            " WHERE task_id IN (SELECT task_id FROM consent.erasure_task"
            "   WHERE status = 'PENDING' AND due_at <= clock_timestamp()"
            "     AND (%s::bigint[] IS NULL OR task_id = ANY(%s::bigint[]))"
            "   ORDER BY due_at FOR UPDATE SKIP LOCKED LIMIT %s)"
            " RETURNING task_id, artefact_id, principal_id", (only, only, limit)).fetchall()


def run_once(dsn: str | None = None, pepper: str | None = None, limit: int = 10,
             only: list[int] | None = None) -> list[Erased]:
    """Take optional connection settings, pepper, limit and task filter. Claim tasks and erase each,
    marking database errors FAILED; return successful Erased results. Raise PepperMissing when no
    pepper is available."""
    pepper = pepper or pepper_from_environment()
    done = []
    with psycopg.connect(dsn or config.lifecycle_dsn()) as conn:
        for task_id, artefact_id, principal_id in claim(conn, limit, only):
            try:
                done.append(erase_task(conn, pepper, task_id, artefact_id, principal_id))
            except psycopg.Error as exc:
                log.error("erasure task %s failed: %s", task_id, exc)
                with conn.transaction():
                    conn.execute("UPDATE consent.erasure_task SET status = 'FAILED' WHERE task_id = %s",
                                 (task_id,))
    return done


def main(argv: list[str] | None = None) -> int:
    """Parse worker arguments and run once or poll. Return an exit code when it stops; processing
    changes PostgreSQL rows and audit events."""
    parser = argparse.ArgumentParser(description="Erase governed rows for due erasure tasks.")
    parser.add_argument("--loop", type=float, default=None, help="poll every SECONDS instead of once")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        pepper = pepper_from_environment()
    except PepperMissing as exc:
        print(f"worker: {exc}", file=sys.stderr)
        return 2
    while True:
        for e in run_once(pepper=pepper):
            print(f"task {e.task_id}: erased {e.rows} from lineage {e.lineage_id};"
                  f" retained {e.retained}; handle pseudonymised: {e.handle_rewritten}")
        if args.loop is None:
            return 0
        time.sleep(args.loop)


if __name__ == "__main__":
    sys.exit(main())
