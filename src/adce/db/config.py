"""Connection settings, read from the environment with local Docker defaults.

Eight PostgreSQL identities exist and are kept apart deliberately:

- app: ``adce_app``, the only role applications use. Owns nothing.
- lifecycle: ``adce_lifecycle``, erases rows no purpose can read. Owns nothing.
- ingest: ``adce_ingest``, projects verified artefacts and withdrawals. Owns
  nothing and has no access to governed tables.
- fence: ``adce_fence``, signals ``adce_app`` sessions whose snapshot predates a
  withdrawal (F1). Reads no governed or consent table; holds pg_signal_backend.
- auditor: ``adce_auditor``, SELECT only; evaluates the read predicate as of an instant it declares (F5).
- demo: ``adce_demo``, a member of ``adce_app`` that cannot SET ROLE to it: runs the demo page's "Ask it yourself" box.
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


def fence_dsn() -> str:
    """``adce_fence``: the F1 fence worker. Outside the data path (migration 027)."""
    return os.environ.get("PG_FENCE_DSN") or _dsn("adce_fence", "FENCE_PASSWORD", "devfence")


def auditor_dsn() -> str:
    """``adce_auditor``: reads the past (F5). SELECT only; its policy evaluates the predicate at app.as_of."""
    return os.environ.get("PG_AUDITOR_DSN") or _dsn("adce_auditor", "AUDITOR_PASSWORD", "devauditor")


def demo_dsn() -> str:
    """``adce_demo``: adce_app's grants and policies for statements a visitor typed (migration 033)."""
    return os.environ.get("PG_DEMO_DSN") or _dsn("adce_demo", "DEMO_PASSWORD", "devdemo")


def owner_dsn() -> str:
    return os.environ.get("PG_OWNER_DSN") or _dsn("adce_owner", "OWNER_PASSWORD", "devpassword")


def superuser_dsn() -> str:
    return os.environ.get("PG_SUPERUSER_DSN") or _dsn("postgres", "POSTGRES_PASSWORD", "devsuper")


def mongo_uri() -> str:
    return os.environ.get("MONGO_URI", "mongodb://localhost:27017/adce_evidence")


# The audit anchor store (docs/design/DATA_MODEL.md section 8): a second MongoDB, with
# authentication on, kept apart from the evidence store. Three identities, so
# that the one the application writes with can do nothing but insert:
#
# - anchor_writer: insert on the ``anchors`` collection and nothing else.
# - anchor_reader: find on it and nothing else; used by verification.
# - anchor_admin: the store's root user; provisions the roles and resets the
#   store when the seed reloads. Never used on the request path.
#
# Anchoring is switched on by ANCHOR_WRITER_URI being set in the environment
# (the Compose api service sets it); with it unset nothing is anchored.

def anchor_database() -> str:
    return os.environ.get("ANCHOR_DATABASE", "adce_anchor")


def anchor_uri(user: str, password_var: str, default_password: str,
               database: str | None = None, auth_db: str | None = None) -> str:
    host = os.environ.get("ANCHOR_HOST", "localhost")
    port = os.environ.get("ANCHOR_PORT", "27018")
    password = os.environ.get(password_var, default_password)
    return f"mongodb://{user}:{password}@{host}:{port}/?authSource={auth_db or database or anchor_database()}"


def anchor_writer_uri(database: str | None = None) -> str:
    return os.environ.get("ANCHOR_WRITER_URI") or anchor_uri(
        "anchor_writer", "ANCHOR_WRITER_PASSWORD", "devanchorwriter", database)


def anchor_reader_uri(database: str | None = None) -> str:
    return os.environ.get("ANCHOR_READER_URI") or anchor_uri(
        "anchor_reader", "ANCHOR_READER_PASSWORD", "devanchorreader", database)


def anchor_admin_uri() -> str:
    return os.environ.get("ANCHOR_ADMIN_URI") or anchor_uri(
        "anchor_admin", "ANCHOR_ADMIN_PASSWORD", "devanchoradmin", auth_db="admin")


# The key store (F3): a keys database on the same second MongoDB, one service user with find, insert and remove on
# one collection. Key destruction at withdrawal runs when KEY_SERVICE_URI is set in the environment.
def key_database() -> str:
    return os.environ.get("KEY_DATABASE", "adce_keys")


def key_service_uri(database: str | None = None) -> str:
    return os.environ.get("KEY_SERVICE_URI") or anchor_uri("key_service", "KEY_SERVICE_PASSWORD", "devkeyservice", database or key_database())


def key_service_configured() -> bool:
    return bool(os.environ.get("KEY_SERVICE_URI"))


def anchoring_configured() -> bool:
    return bool(os.environ.get("ANCHOR_WRITER_URI"))


def anchor_verification_configured() -> bool:
    return bool(os.environ.get("ANCHOR_READER_URI"))
