"""Connection settings, read from the environment with local Docker defaults.

Five PostgreSQL identities exist and are kept apart deliberately:

- app: ``adce_app``, the only role applications use. Owns nothing.
- lifecycle: ``adce_lifecycle``, erases rows no purpose can read. Owns nothing.
- ingest: ``adce_ingest``, projects verified artefacts and withdrawals. Owns
  nothing and has no access to governed tables.
- owner: ``adce_owner``, owns the schema and runs migrations.
- superuser: the bootstrap ``postgres`` role. Used by the seed loader and by
  the adversarial cases that document the superuser bypass (TESTING.md C2).
"""

import os

_HOST = os.environ.get("PG_HOST", "localhost")
_PORT = os.environ.get("PG_PORT", "5432")
_DB = os.environ.get("PG_DATABASE", "adce")


def _dsn(user: str, password_var: str, default_password: str) -> str:
    password = os.environ.get(password_var, default_password)
    return f"postgresql://{user}:{password}@{_HOST}:{_PORT}/{_DB}"


def app_dsn() -> str:
    return os.environ.get("PG_APP_DSN") or _dsn("adce_app", "APP_PASSWORD", "devapp")


def lifecycle_dsn() -> str:
    return os.environ.get("PG_LIFECYCLE_DSN") or _dsn(
        "adce_lifecycle", "LIFECYCLE_PASSWORD", "devlifecycle"
    )


def ingest_dsn() -> str:
    return os.environ.get("PG_INGEST_DSN") or _dsn("adce_ingest", "INGEST_PASSWORD", "devingest")


def owner_dsn() -> str:
    return os.environ.get("PG_OWNER_DSN") or _dsn("adce_owner", "OWNER_PASSWORD", "devpassword")


def superuser_dsn() -> str:
    return os.environ.get("PG_SUPERUSER_DSN") or _dsn("postgres", "POSTGRES_PASSWORD", "devsuper")


def mongo_uri() -> str:
    return os.environ.get("MONGO_URI", "mongodb://localhost:27017/adce_evidence")
