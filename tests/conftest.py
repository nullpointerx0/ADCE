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



# ------------------------------------------------------------ the audit anchor store

ANCHOR_TEST_DB = "adce_anchor_test"


@pytest.fixture(scope="session", autouse=True)
def _tests_never_write_the_real_anchor_store():
    """Point the default anchor database at the test one for the whole run.

    The signed anchors of the real store are evidence of the real log. Several tests (ingestion, erasure,
    the audit demonstration) add log entries and rewind the log afterwards; an anchor taken while those
    entries exist, in the real store, would outlive the rewind and the live chain would then verify BROKEN
    (CHAIN_SHORTER_THAN_ANCHOR) on a database nobody tampered with. Found 2026-11-21 by a test of the demo
    page's audit panel. This sets only an environment variable; it opens no connection.
    """
    mp = pytest.MonkeyPatch()
    mp.setenv("ANCHOR_DATABASE", ANCHOR_TEST_DB)
    yield
    mp.undo()


@pytest.fixture(scope="session")
def anchor_store() -> dict:
    """The anchor store (a second, authenticated MongoDB), test database, roles provisioned.

    A store that cannot be reached is a failure, as for the other services.
    """
    from pymongo.errors import PyMongoError

    from adce.audit import anchor

    try:
        anchor.provision(config.anchor_admin_uri(), ANCHOR_TEST_DB)
    except PyMongoError as exc:
        pytest.fail(f"cannot reach the anchor store; run `make up migrate` first: {exc}")
    return {
        "db": ANCHOR_TEST_DB,
        "writer": config.anchor_uri("anchor_writer", "ANCHOR_WRITER_PASSWORD", "devanchorwriter", ANCHOR_TEST_DB),
        "reader": config.anchor_uri("anchor_reader", "ANCHOR_READER_PASSWORD", "devanchorreader", ANCHOR_TEST_DB),
        "admin": config.anchor_admin_uri(),
    }


@pytest.fixture
def anchors(anchor_store) -> dict:
    """The test anchor store, emptied before the test."""
    from adce.audit import anchor

    anchor.reset(anchor_store["admin"], anchor_store["db"])
    return anchor_store


@pytest.fixture
def anchor_key():
    from cryptography.hazmat.primitives.asymmetric import ec

    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def anchor_env(anchors, anchor_key, tmp_path, monkeypatch) -> dict:
    """Anchoring switched on for the code under test: the test store and a throwaway signing key."""
    from adce.audit import anchor

    anchor.write_key_pair(tmp_path, anchor_key)
    monkeypatch.setenv("ANCHOR_WRITER_URI", anchors["writer"])
    monkeypatch.setenv("ANCHOR_READER_URI", anchors["reader"])
    monkeypatch.setenv("ANCHOR_DATABASE", anchors["db"])
    monkeypatch.setenv("ANCHOR_KEY_DIR", str(tmp_path))
    return {**anchors, "key": anchor_key}


# ------------------------------------------------------------ the key store (F3)

@pytest.fixture
def keys(anchors, monkeypatch):
    """A test key store (its own database on the second MongoDB), a random KEK, emptied before and after."""
    import os

    from adce.crypto import shred

    database = "adce_keys_test"
    monkeypatch.setenv("ADCE_KEK", os.urandom(32).hex())
    monkeypatch.setenv("KEY_DATABASE", database)
    shred.provision(config.anchor_admin_uri(), database)
    shred.reset(config.anchor_admin_uri(), database)
    yield {"database": database, "admin": config.anchor_admin_uri()}
    shred.reset(config.anchor_admin_uri(), database)
    shred._cache.clear()


