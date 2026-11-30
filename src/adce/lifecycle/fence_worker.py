# Flow: after withdrawal, handle old sessions that may still hold stale snapshots.
# Reads: withdrawal fences and PostgreSQL session activity.
# Writes: records fence decisions and events, signals sessions and marks work complete.
# Security: recording before signalling supports recovery without losing the audit trail.
# Demo: Stale readers.
"""The fence worker (F1, FEATURES_V2.md): bound the sessions that cannot see a withdrawal.

A transaction that began before a withdrawal committed keeps reading the withdrawn rows until it
ends (DECISIONS.md D7, attack D2): its snapshot predates the withdrawal, and the policy's own
lookup of the artefact is served from that snapshot. Mechanism 1 (a conjunct in every adce_app
policy) stops such a session reading past its bound. This worker is mechanism 2: it acts on the
sessions themselves, so the exposure does not depend on the session's own cooperation.

    python -m adce.lifecycle.fence_worker provision        grant the predefined roles (superuser, once)
    python -m adce.lifecycle.fence_worker once [--action cancel|terminate]
    python -m adce.lifecycle.fence_worker loop [--interval SECONDS] [--action ...]

It connects as ``adce_fence``: no access to any governed or consent table, ``pg_signal_backend`` to
signal, ``pg_read_all_stats`` to read ``pg_stat_activity``, INSERT on the audit log. For each
unprocessed fence (a row the withdrawal trigger wrote, migration 027):

A. In one transaction: find the ``adce_app`` sessions whose ``backend_xmin`` is at least as old as the
   withdrawing transaction's id (their snapshot cannot see the withdrawal), write one FENCED event
   for each (pid and backend start in the payload) and record the chosen sessions on the fence row.
B. Signal each chosen session, if the same backend (same pid and start time: pids are reused) is
   still there.
C. In a second transaction: mark the fence processed, with the counts.

The decision is committed before any signal and the sessions are recorded with it, so a worker that
crashes between the steps is resumed without choosing again, without a duplicate event and without
a signalled session lacking its audit entry. Conservative by construction: a session whose snapshot is
old only because some other transaction holds the oldest xmin back also matches. Those are false
positives; the harness reports them (bench/f1.py).

``cancel`` interrupts a running query. A session idle in a transaction has none, so it is untouched
by ``cancel``: the commonest stale reader is bounded only by ``terminate``, or by mechanism 1.
"""

import argparse
import json
import logging
import os
import sys
import time

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from adce.db import config

log = logging.getLogger("adce.lifecycle.fence_worker")

ACTIONS = ("cancel", "terminate")
ACTOR = "fence-worker"

STALE_SESSIONS = """
SELECT pid, backend_start::text, backend_start
FROM pg_stat_activity
WHERE usename = 'adce_app' AND datname = current_database() AND pid <> pg_backend_pid()
  AND backend_xmin IS NOT NULL AND age(backend_xmin) >= age(%s::xid8::xid)
ORDER BY pid
"""


class Crash(RuntimeError):
    """Raised by ``fail_after`` to simulate the worker dying between steps (test F1.8).

    Viva: Test exception for a simulated worker crash between committed phases. It has no database
    effect by itself."""


def default_action() -> str:
    """Read FENCE_ACTION and return the configured signal action or cancel. It does not access a database."""
    return os.environ.get("FENCE_ACTION", "cancel")


def provision(superuser_dsn: str | None = None) -> None:
    """The grants the owner cannot make: pg_signal_backend and pg_read_all_stats to adce_fence.

    Viva: Take an optional superuser DSN. Grant the fence role its required PostgreSQL memberships
    and set its password; raise if the role is missing. It does not modify MongoDB."""
    with psycopg.connect(superuser_dsn or config.superuser_dsn(), autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'adce_fence'").fetchone():
            raise RuntimeError("adce_fence does not exist; run make migrate first")
        # The role is NOINHERIT (migration 027), so each membership must say it is inherited: the
        # per-grant option of PostgreSQL 16 and later, with no change to the role itself.
        conn.execute("GRANT pg_signal_backend, pg_read_all_stats TO adce_fence WITH INHERIT TRUE")
        password = os.environ.get("FENCE_PASSWORD", "devfence")
        conn.execute(sql.SQL("ALTER ROLE adce_fence PASSWORD {}").format(sql.Literal(password)))


def _unprocessed(conn, only):
    if only is not None:
        return conn.execute(
            "SELECT fence_id, artefact_id, fence_xid::text, decided FROM consent.withdrawal_fence"
            " WHERE processed_at IS NULL AND fence_id = ANY(%s) ORDER BY fence_id", (list(only),)).fetchall()
    return conn.execute(
        "SELECT fence_id, artefact_id, fence_xid::text, decided FROM consent.withdrawal_fence"
        " WHERE processed_at IS NULL ORDER BY fence_id").fetchall()


# Lock one fence and record the chosen sessions before sending any signal.
def _decide(conn, fence_id, artefact_id, fence_xid, action):
    """Phase A. Returns (sessions_seen, decided) after committing them with their FENCED events."""
    with conn.transaction():
        locked = conn.execute(
            "SELECT decided FROM consent.withdrawal_fence WHERE fence_id = %s AND processed_at IS NULL"
            " FOR UPDATE SKIP LOCKED", (fence_id,)).fetchone()
        if locked is None:
            return None, None            # another worker holds it, or it was processed meanwhile
        if locked[0] is not None:
            decided = locked[0]
            return len(decided), decided
        found = conn.execute(STALE_SESSIONS, (fence_xid,)).fetchall()
        decided = [{"pid": pid, "backendStart": started} for pid, started, _ in found]
        for item in decided:
            conn.execute(
                "INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload)"
                " VALUES (%s, 'FENCED', %s, %s)",
                (artefact_id, ACTOR, Jsonb({"fenceId": str(fence_id), "pid": str(item["pid"]),
                                           "backendStart": item["backendStart"], "action": action})))
        conn.execute("UPDATE consent.withdrawal_fence SET decided = %s, action = %s WHERE fence_id = %s",
                     (Jsonb(decided), action, fence_id))
        return len(decided), decided


def _signal(conn, decided, action) -> int:
    function = "pg_terminate_backend" if action == "terminate" else "pg_cancel_backend"
    signalled = 0
    for item in decided:
        # The same backend only: a pid can be reused by a later, unrelated session.
        row = conn.execute(
            f"SELECT {function}(pid) FROM pg_stat_activity WHERE pid = %s AND backend_start::text = %s"
            " AND usename = 'adce_app'", (item["pid"], item["backendStart"])).fetchone()
        if row and row[0]:
            signalled += 1
    return signalled


# Resume unfinished fences using the previously recorded decision and action.
def run_once(action: str | None = None, only=None, dsn: str | None = None, fail_after: str | None = None) -> dict:
    """Process every unprocessed fence (or those in ``only``). Returns the counts.

    Viva: Take an action and optional fence filter, DSN and test failure point. Record decisions,
    signal selected PostgreSQL sessions and mark fences processed; return counts. Invalid actions
    raise ValueError and test failures raise Crash."""
    action = action or default_action()
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {ACTIONS}, not {action!r}")
    summary = {"fences": 0, "sessions_seen": 0, "sessions_actioned": 0, "action": action, "per_fence": []}
    with psycopg.connect(dsn or config.fence_dsn(), autocommit=True) as conn:
        for fence_id, artefact_id, fence_xid, _ in _unprocessed(conn, only):
            seen, decided = _decide(conn, fence_id, artefact_id, fence_xid, action)
            if decided is None:
                continue
            if fail_after == "decided":
                raise Crash("simulated crash after the decision was committed")
            # A resumed fence uses the action it was decided under, so the audit entries stay true.
            used = conn.execute("SELECT action FROM consent.withdrawal_fence WHERE fence_id = %s",
                                (fence_id,)).fetchone()[0] or action
            actioned = _signal(conn, decided, used)
            if fail_after == "signalled":
                raise Crash("simulated crash after the signals were sent")
            with conn.transaction():
                conn.execute(
                    "UPDATE consent.withdrawal_fence SET processed_at = clock_timestamp(), sessions_seen = %s,"
                    " sessions_actioned = %s, action = %s WHERE fence_id = %s AND processed_at IS NULL",
                    (seen, actioned, used, fence_id))
            summary["fences"] += 1
            summary["sessions_seen"] += seen
            summary["sessions_actioned"] += actioned
            summary["per_fence"].append({"fence_id": fence_id, "seen": seen, "actioned": actioned, "action": used})
    return summary


def main(argv: list[str] | None = None) -> int:
    """Parse provision, once or loop arguments. Provision changes PostgreSQL role settings; processing
    records fences and can signal sessions. Return an exit code on completion."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("provision", "once", "loop"))
    parser.add_argument("--action", choices=ACTIONS, default=None)
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args(argv)
    if args.command == "provision":
        provision()
        print("adce_fence holds pg_signal_backend and pg_read_all_stats")
        return 0
    if args.command == "once":
        print(json.dumps(run_once(args.action), indent=2))
        return 0
    while True:
        result = run_once(args.action)
        if result["fences"]:
            print(json.dumps(result), flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
