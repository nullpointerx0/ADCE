"""What a result was measured on: commit, seed, versions, machine (EVALUATION.md rules)."""

import os
import platform
import subprocess
import sys
from datetime import UTC, datetime

import psycopg
import z3

from adce.db import config as dbconfig


def _git(*args) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False).stdout.strip()


def dataset(name: str) -> dict:
    """What is loaded: row counts, read from the database, and the seeds that made it."""
    from adce.seed import large

    with psycopg.connect(dbconfig.superuser_dsn()) as conn:
        counts = conn.execute("""SELECT
            (SELECT count(*) FROM consent.data_principal),
            (SELECT count(*) FROM consent.data_principal WHERE cm_handle LIKE 'pop-%'),
            (SELECT count(*) FROM consent.consent_artefact), (SELECT count(*) FROM app.txn),
            pg_database_size(current_database())""").fetchone()
    return {"name": name, "principals": counts[0], "large_principals": counts[1],
            "artefacts": counts[2], "txn_rows": counts[3], "database_bytes": counts[4],
            "large_seed": large.LARGE_SEED if counts[1] else None}


def collect(config: dict, free_disk_gb: float) -> dict:
    with psycopg.connect(dbconfig.superuser_dsn()) as conn:
        server = conn.execute("SHOW server_version").fetchone()[0]
        isolation = conn.execute("SHOW default_transaction_isolation").fetchone()[0]
    return {
        "started_at": datetime.now(UTC).isoformat(),
        "git_commit": _git("rev-parse", "HEAD"),
        "git_branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "git_dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
        "seed": config["seed"],
        "config": config,
        "postgresql": server,
        "default_isolation": isolation,
        "python": sys.version.split()[0],
        "z3": z3.get_version_string(),
        "platform": platform.platform(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "free_disk_gb_at_start": round(free_disk_gb, 1),
        "notes": "single machine, single client, idle load; Docker Desktop on Windows",
    }
