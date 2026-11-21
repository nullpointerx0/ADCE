"""Shared fixtures. Database fixtures connect to the Docker Compose services.

A database that cannot be reached is a test failure, not a skip: a skipped
adversarial suite looks the same as a passing one in a summary.
"""

import os
from collections.abc import Iterator

import psycopg
import pytest

from adce.db import config
from adce.seed import generate


def _connect(dsn: str, role: str) -> psycopg.Connection:
    try:
        return psycopg.connect(dsn, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.fail(f"cannot connect as {role}; run `make up migrate seed` first: {exc}")


@pytest.fixture
def app_conn() -> Iterator[psycopg.Connection]:
    conn = _connect(config.app_dsn(), "adce_app")
    yield conn
    conn.close()


@pytest.fixture
def lifecycle_conn() -> Iterator[psycopg.Connection]:
    conn = _connect(config.lifecycle_dsn(), "adce_lifecycle")
    yield conn
    conn.close()


@pytest.fixture
def ingest_conn() -> Iterator[psycopg.Connection]:
    conn = _connect(config.ingest_dsn(), "adce_ingest")
    yield conn
    conn.close()


@pytest.fixture
def owner_conn() -> Iterator[psycopg.Connection]:
    conn = _connect(config.owner_dsn(), "adce_owner")
    yield conn
    conn.close()


@pytest.fixture
def super_conn() -> Iterator[psycopg.Connection]:
    conn = _connect(config.superuser_dsn(), "superuser")
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def seeded() -> dict[str, dict]:
    """Artefact ids and expected row counts for each fixture principal.

    Counts are read as superuser, which is not subject to RLS, so they are
    the ground truth that RLS-filtered reads are compared against.
    """
    conn = _connect(config.superuser_dsn(), "superuser")
    with conn:
        total = conn.execute("SELECT count(*) FROM app.txn").fetchone()[0]
        if total == 0:
            pytest.fail("no governed rows; run `make seed` first")
        fixtures = {}
        for handle in (
            generate.FIXTURE_ACTIVE,
            generate.FIXTURE_WITHDRAWN,
            generate.FIXTURE_EXPIRED,
            generate.FIXTURE_PAST_DATA_LIFE,
            generate.FIXTURE_SUPERSEDED,
        ):
            rows = conn.execute(
                """
                SELECT a.artefact_id, a.status::text,
                       (SELECT count(*) FROM app.txn t WHERE t.artefact_id = a.artefact_id)
                FROM consent.consent_artefact a
                JOIN consent.data_principal p USING (principal_id)
                WHERE p.cm_handle = %s
                ORDER BY a.status
                """,
                (handle,),
            ).fetchall()
            fixtures[handle] = {
                status: {"artefact_id": artefact_id, "txn_rows": count}
                for artefact_id, status, count in rows
            }
    print(f"seeded data: seed={os.environ.get('SEED', generate.DEFAULT_SEED)} txn_rows={total}")
    return fixtures

