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
