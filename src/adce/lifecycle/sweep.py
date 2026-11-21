"""The expiry and data-life sweep, on pg_cron as adce_lifecycle (migration 025).

    python -m adce.lifecycle.sweep              run one sweep now
    python -m adce.lifecycle.sweep --schedule   schedule it every five minutes
    python -m adce.lifecycle.sweep --unschedule remove the schedule

A pg_cron job runs as the role that schedules it, so scheduling connects as
adce_lifecycle (verified 2026-11-21, DECISIONS.md D5). The development seed
does not schedule it: its fixtures show artefacts that have expired, rows
past their data life and withdrawn lineages before erasure, and a running
sweep would erase them. A deployment schedules it with ``make sweep-schedule``.
"""

import argparse
import sys

import psycopg

from adce.db import config

JOB = "adce-sweep"
SCHEDULE = "*/5 * * * *"
COMMAND = "SELECT * FROM consent.lifecycle_sweep()"


def run_once(dsn: str | None = None) -> tuple[int, int]:
    """Sweep now. Returns (rows erased, parents retained because of live children)."""
    with psycopg.connect(dsn or config.lifecycle_dsn()) as conn:
        return conn.execute(COMMAND).fetchone()


def schedule(dsn: str | None = None) -> int:
    with psycopg.connect(dsn or config.lifecycle_dsn(), autocommit=True) as conn:
        return conn.execute("SELECT cron.schedule(%s, %s, %s)", (JOB, SCHEDULE, COMMAND)).fetchone()[0]


def unschedule(dsn: str | None = None) -> bool:
    with psycopg.connect(dsn or config.lifecycle_dsn(), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM cron.job WHERE jobname = %s", (JOB,)).fetchone()
        return bool(exists) and conn.execute("SELECT cron.unschedule(%s)", (JOB,)).fetchone()[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--schedule", action="store_true")
    group.add_argument("--unschedule", action="store_true")
    args = parser.parse_args(argv)
    if args.schedule:
        print(f"scheduled pg_cron job {schedule()} '{JOB}' ({SCHEDULE}) as adce_lifecycle")
    elif args.unschedule:
        print("unscheduled" if unschedule() else "no sweep job was scheduled")
    else:
        erased, retained = run_once()
        print(f"sweep erased {erased} rows; retained {retained} parents with live children")
    return 0


if __name__ == "__main__":
    sys.exit(main())
