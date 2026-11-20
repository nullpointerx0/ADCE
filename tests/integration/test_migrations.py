from pathlib import Path

from adce.db.migrate import discover

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


def test_every_migration_on_disk_is_applied_unchanged(owner_conn):
    applied = dict(
        owner_conn.execute("SELECT version, checksum FROM public.schema_migration").fetchall()
    )
    on_disk = {m.version: m.checksum for m in discover(MIGRATIONS)}
    assert applied == on_disk


def test_app_role_can_log_in(app_conn):
    assert app_conn.execute("SELECT current_user").fetchone()[0] == "adce_app"


def test_content_digest_column_states_the_signing_input_definition(owner_conn):
    # Migration 020: SIGNING.md section 6a item 5 is the one definition.
    comment = owner_conn.execute(
        "SELECT col_description('consent.consent_artefact'::regclass, attnum)"
        " FROM pg_attribute WHERE attrelid = 'consent.consent_artefact'::regclass"
        " AND attname = 'content_digest'"
    ).fetchone()[0]
    assert comment.startswith("sha256 (hex) of the signing input")
