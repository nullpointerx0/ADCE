# Viva: apply numbered SQL files once and reject changed checksums for already-applied migrations.
"""Forward-only migration runner.

Applies ``NNN_description.sql`` files in order, each in its own transaction,
as the schema owner. Applied migrations are recorded with a checksum, and a
changed checksum aborts the run: an applied migration is never edited.
"""

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

from adce.db import config

MIGRATION_NAME = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")


class MigrationError(Exception):
    pass


@dataclass(frozen=True)
class Migration:
    version: str
    filename: str
    body: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()


# Read numbered SQL files in order and reject missing or duplicate versions.
def discover(directory: Path) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        match = MIGRATION_NAME.match(path.name)
        if not match:
            raise MigrationError(f"migration file name not NNN_description.sql: {path.name}")
        body = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
        migrations.append(Migration(match.group(1), path.name, body))

    versions = [m.version for m in migrations]
    if len(set(versions)) != len(versions):
        raise MigrationError(f"duplicate migration numbers in {directory}")
    expected = [f"{n:03d}" for n in range(1, len(migrations) + 1)]
    if versions != expected:
        raise MigrationError(f"migration numbers must be contiguous from 001, found {versions}")
    return migrations


# A checksum mismatch stops the run instead of silently changing migration history.
def pending(migrations: list[Migration], applied: dict[str, str]) -> list[Migration]:
    """Return migrations not yet applied, after checking applied ones are unchanged."""
    for m in migrations:
        if m.version in applied and applied[m.version] != m.checksum:
            raise MigrationError(f"applied migration {m.filename} has been edited")
    unknown = set(applied) - {m.version for m in migrations}
    if unknown:
        raise MigrationError(f"database has migrations not on disk: {sorted(unknown)}")
    return [m for m in migrations if m.version not in applied]


def _ensure_ledger(conn: psycopg.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS public.schema_migration (
          version     text PRIMARY KEY,
          filename    text NOT NULL,
          checksum    char(64) NOT NULL,
          applied_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )


# Apply each pending migration and its ledger entry in the same transaction.
def migrate(
    dsn: str, directory: Path, app_password: str | None, lifecycle_password: str | None = None,
    ingest_password: str | None = None, fence_password: str | None = None,
    auditor_password: str | None = None, demo_password: str | None = None,
) -> list[str]:
    migrations = discover(directory)
    applied_now = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.transaction():
            _ensure_ledger(conn)
        rows = conn.execute("SELECT version, checksum FROM public.schema_migration").fetchall()
        for m in pending(migrations, dict(rows)):
            with conn.transaction():
                conn.execute(m.body)
                conn.execute(
                    "INSERT INTO public.schema_migration (version, filename, checksum)"
                    " VALUES (%s, %s, %s)",
                    (m.version, m.filename, m.checksum),
                )
            applied_now.append(m.filename)

        for role, password in (("adce_app", app_password), ("adce_lifecycle", lifecycle_password),
                               ("adce_ingest", ingest_password), ("adce_fence", fence_password),
                               ("adce_auditor", auditor_password), ("adce_demo", demo_password)):
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            if password and exists:
                # ALTER ROLE takes no bind parameters, so the literal is quoted client side.
                conn.execute(
                    sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(password)
                    )
                )
    return applied_now


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=None, help="owner DSN (default: PG_OWNER_DSN)")
    parser.add_argument("--dir", default="migrations", type=Path)
    args = parser.parse_args(argv)

    try:
        applied = migrate(
            args.dsn or config.owner_dsn(),
            args.dir,
            os.environ.get("APP_PASSWORD", "devapp"),
            os.environ.get("LIFECYCLE_PASSWORD", "devlifecycle"),
            os.environ.get("INGEST_PASSWORD", "devingest"),
            os.environ.get("FENCE_PASSWORD", "devfence"),
            os.environ.get("AUDITOR_PASSWORD", "devauditor"),
            os.environ.get("DEMO_PASSWORD", "devdemo"),
        )
    except MigrationError as exc:
        print(f"migration refused: {exc}", file=sys.stderr)
        return 1

    for name in applied:
        print(f"applied {name}")
    if not applied:
        print("no pending migrations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
