"""A dump and restore as adce_owner still works after set_config is revoked.

pg_dump output calls pg_catalog.set_config, so the A5b fix grants EXECUTE on
it back to adce_owner. This runs the cycle a hand-over would: pg_dump of the
consent and app schemas as adce_owner, restored with psql as adce_owner into
an empty database, stopping on the first error. pg_dump and psql run inside
the postgres container so the client matches the server version.

The dump runs with --enable-row-security: the owner is bound by forced RLS,
so it dumps every consent row and no governed row, which is asserted, since
it shows pg_dump is not a way around enforcement either.
"""

import os
import subprocess
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from adce.db import config

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = "adce_restore_test"


def _in_container(command: str) -> subprocess.CompletedProcess:
    password = os.environ.get("OWNER_PASSWORD", "devpassword")
    return subprocess.run(
        ["docker", "compose", "exec", "-T", "-e", f"PGPASSWORD={password}", "postgres",
         "sh", "-c", command],
        cwd=ROOT, capture_output=True, text=True, timeout=300, check=False,
    )


@pytest.fixture
def scratch_db():
    with psycopg.connect(config.superuser_dsn(), autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {SCRATCH} OWNER adce_owner")
    yield SCRATCH
    with psycopg.connect(config.superuser_dsn(), autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)")


def test_dump_and_restore_as_owner(scratch_db, seeded):
    dump = _in_container(
        "pg_dump -h localhost -U adce_owner -d adce -n consent -n app"
        " --enable-row-security"
    )
    assert dump.returncode == 0, dump.stderr
    assert "pg_catalog.set_config(" in dump.stdout  # the call the grant exists for

    restore = subprocess.run(
        ["docker", "compose", "exec", "-T", "-e",
         f"PGPASSWORD={os.environ.get('OWNER_PASSWORD', 'devpassword')}", "postgres",
         "psql", "-h", "localhost", "-U", "adce_owner", "-d", scratch_db,
         "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=ROOT, input=dump.stdout, capture_output=True, text=True, timeout=300, check=False,
    )
    assert restore.returncode == 0, restore.stderr

    with psycopg.connect(config.superuser_dsn()) as source, psycopg.connect(
        make_conninfo(config.superuser_dsn(), dbname=scratch_db)
    ) as restored:
        for table in ("consent.consent_artefact", "consent.artefact_purpose",
                      "consent.data_principal"):
            count = f"SELECT count(*) FROM {table}"
            assert restored.execute(count).fetchone()[0] == source.execute(count).fetchone()[0]
        # The owner's dump carries no governed row: forced RLS applied to pg_dump too.
        assert source.execute("SELECT count(*) FROM app.txn").fetchone()[0] > 0
        assert restored.execute("SELECT count(*) FROM app.txn").fetchone()[0] == 0
        # Enforcement came across with the schema.
        assert restored.execute(
            "SELECT count(*) FROM pg_policy WHERE polrelid = 'app.txn'::regclass"
        ).fetchone()[0] == 6
