"""Migration 007 backfills lineage_id on governed tables that already hold rows.

The case 007 was edited for (CLAUDE.md, DECISIONS.md D8): a database at 006
with governed rows. Built in a scratch database so the shared one is untouched.

Rows are inserted as superuser, the way every pre-007 database got its rows
(the seed loader). adce_app cannot insert at 006: the only policies then are
SELECT policies, which is the gap FIXES.md item 2 closes.
"""

import shutil
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from adce.db import config
from adce.db.migrate import migrate

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
SCRATCH = "adce_migtest_007"
GOVERNED = ["customer", "account", "txn", "loan_application"]


@pytest.fixture
def scratch_db():
    with psycopg.connect(config.superuser_dsn(), autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {SCRATCH} OWNER adce_owner")
    yield (
        make_conninfo(config.owner_dsn(), dbname=SCRATCH),
        make_conninfo(config.superuser_dsn(), dbname=SCRATCH),
    )
    with psycopg.connect(config.superuser_dsn(), autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)")


def _populate_at_006(conn: psycopg.Connection) -> dict[str, uuid.UUID]:
    """Consent rows with a supersession chain A -> B and an unrelated root C,
    and governed rows in every table tagged with each of them."""
    cm, fid, principal = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "INSERT INTO consent.consent_manager VALUES (%s, 'CM', 'REG-1', 'pem', now())", (cm,)
    )
    conn.execute("INSERT INTO consent.data_fiduciary VALUES (%s, 'F', false)", (fid,))
    conn.execute("INSERT INTO consent.purpose VALUES ('LOAN_ASSESSMENT', 'loan', 365)")
    conn.execute("INSERT INTO consent.data_principal VALUES (%s, 'p@cm', now())", (principal,))
    for artefact, status, supersedes in [(a, "SUPERSEDED", None), (b, "ACTIVE", a),
                                         (c, "ACTIVE", None)]:
        conn.execute(
            """
            INSERT INTO consent.consent_artefact
              (artefact_id, principal_id, fiduciary_id, cm_id, consent_start, consent_expiry,
               data_life_days, status, supersedes_id, source_doc_id, content_digest)
            VALUES (%s, %s, %s, %s, now() - interval '1 day', now() + interval '1 year',
                    365, %s, %s, 'test', repeat('0', 64))
            """,
            (artefact, principal, fid, cm, status, supersedes),
        )
    customer = conn.execute(
        "INSERT INTO app.customer (principal_id, full_name, phone, artefact_id)"
        " VALUES (%s, 'X', '0', %s) RETURNING customer_id",
        (principal, a),
    ).fetchone()[0]
    account = conn.execute(
        "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id)"
        " VALUES (%s, 'SAVINGS', current_date, %s) RETURNING account_id",
        (customer, b),
    ).fetchone()[0]
    for artefact in (a, b, c):
        conn.execute(
            "INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id)"
            " VALUES (%s, 1.00, now(), 'FUEL', %s)",
            (account, artefact),
        )
    conn.execute(
        "INSERT INTO app.loan_application (customer_id, amount_requested, status, artefact_id)"
        " VALUES (%s, 100.00, 'SUBMITTED', %s)",
        (customer, c),
    )
    return {"a": a, "b": b, "c": c}


def test_007_backfills_lineage_on_populated_governed_tables(scratch_db, tmp_path):
    owner_dsn, super_dsn = scratch_db
    for path in sorted(MIGRATIONS.glob("00[1-6]_*.sql")):
        shutil.copy(path, tmp_path / path.name)
    assert migrate(owner_dsn, tmp_path, app_password=None)[-1] == "006_grants.sql"

    with psycopg.connect(super_dsn) as conn:
        ids = _populate_at_006(conn)
        before = {t: conn.execute(f"SELECT count(*) FROM app.{t}").fetchone()[0] for t in GOVERNED}
    assert all(before.values())

    applied = migrate(owner_dsn, MIGRATIONS, app_password=None)
    assert "007_lineage_key.sql" in applied

    with psycopg.connect(super_dsn) as conn:
        for t in GOVERNED:
            count, missing, mismatched = conn.execute(
                f"""
                SELECT count(*),
                       count(*) FILTER (WHERE r.lineage_id IS NULL),
                       count(*) FILTER (WHERE r.lineage_id IS DISTINCT FROM a.lineage_id)
                FROM app.{t} r JOIN consent.consent_artefact a USING (artefact_id)
                """
            ).fetchone()
            assert (count, missing, mismatched) == (before[t], 0, 0), t

        # A and its successor B share A's lineage; C is its own.
        lineage = dict(conn.execute(
            "SELECT artefact_id, lineage_id FROM app.txn"
        ).fetchall())
        assert lineage == {ids["a"]: ids["a"], ids["b"]: ids["a"], ids["c"]: ids["c"]}

        forcing = conn.execute(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c
            WHERE c.relnamespace = 'app'::regnamespace AND c.relkind = 'r'
            ORDER BY c.relname
            """
        ).fetchall()
    assert forcing == [(t, True, True) for t in sorted(GOVERNED)]


def test_007_refuses_loudly_if_unforcing_does_not_take_effect(scratch_db, tmp_path):
    # Mutation: 007 without its NO FORCE step. Under forced RLS the owner's
    # backfill reaches no row, and the fallback must stop the migration rather
    # than leave rows with no lineage.
    owner_dsn, super_dsn = scratch_db
    unforce = "EXECUTE format('ALTER TABLE app.%I NO FORCE ROW LEVEL SECURITY', t);"
    for path in sorted(MIGRATIONS.glob("00[1-6]_*.sql")):
        shutil.copy(path, tmp_path / path.name)
    migrate(owner_dsn, tmp_path, app_password=None)
    with psycopg.connect(super_dsn) as conn:
        _populate_at_006(conn)

    original = (MIGRATIONS / "007_lineage_key.sql").read_text(encoding="utf-8")
    assert unforce in original
    (tmp_path / "007_lineage_key.sql").write_text(original.replace(unforce, ""), encoding="utf-8")
    with pytest.raises(psycopg.errors.RaiseException, match="backfill did not reach"):
        migrate(owner_dsn, tmp_path, app_password=None)

    with psycopg.connect(super_dsn) as conn:
        assert conn.execute(
            "SELECT max(version) FROM public.schema_migration"
        ).fetchone()[0] == "006"
