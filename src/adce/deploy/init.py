"""One-shot initialisation of the container stack. Runs once per start, then exits; safe to repeat.

    python -m adce.deploy.init

In order:

1. Refuse to go on if any secret is missing, short, or one of the development values the host workflow uses.
2. Create the Consent Manager keys and the anchor signing key in their volumes if they are not there. Existing
   keys are never replaced: they are per deployment, and replacing them invalidates every signature made with them.
   Copy the anchor's public key, not the private one, into the volume the page server reads.
3. Apply pending migrations (this also sets the role passwords from the environment), provision the anchor store, the
   fence role and the key store, and install and prove the policies when migrations were applied or none is installed.
4. Seed the default data only if the database holds no principal.

Nothing here touches the Docker socket, and nothing is printed that came from a secret.
"""

import os
import sys
import time
from pathlib import Path

import psycopg

from adce.audit import anchor
from adce.compiler import install as policy_install
from adce.crypto import shred
from adce.db import config
from adce.db import migrate as migrator
from adce.deploy.make_env import PLACEHOLDERS, SECRETS
from adce.lifecycle import fence_worker
from adce.seed import generate
from adce.seed import keys as cm_keys

MIN_SECRET_LENGTH = 16


def check_secrets(environ=None) -> list[str]:
    """Problems with the secrets in ``environ`` (names only, never values)."""
    environ = os.environ if environ is None else environ
    problems = []
    for name in SECRETS:
        value = environ.get(name, "")
        if not value:
            problems.append(f"{name} is not set")
        elif value in PLACEHOLDERS:
            problems.append(f"{name} is a placeholder or development value")
        elif len(value) < MIN_SECRET_LENGTH:
            problems.append(f"{name} is shorter than {MIN_SECRET_LENGTH} characters")
    return problems


def say(message: str) -> None:
    print(f"init: {message}", flush=True)


def wait_for(dsn: str, seconds: int = 120) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            with psycopg.connect(dsn, connect_timeout=5):
                return
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def ensure_consent_manager_keys() -> bool:
    """True if keys were created now. A partial set is an error, not something to complete."""
    directory = cm_keys.KEYS_DIR
    names = [n for _, _, stem in cm_keys.CONSENT_MANAGERS
             for n in (cm_keys.private_key_file(stem), cm_keys.public_key_file(stem))]
    present = [n for n in names if (directory / n).is_file()]
    if len(present) == len(names):
        say(f"Consent Manager keys present in {directory}; not replaced")
        return False
    if present:
        raise SystemExit(f"init: only some Consent Manager keys exist in {directory} ({', '.join(present)}); "
                         "remove the keys volume completely, or restore it, rather than mixing keys")
    cm_keys.generate(directory)
    say(f"Consent Manager keys created in {directory}")
    return True


def ensure_anchor_key() -> bool:
    directory = anchor.key_dir()
    private, public = anchor._private_path(directory), anchor._public_path(directory)
    if private.is_file() and public.is_file():
        say(f"anchor signing key present in {directory}; not replaced")
        return False
    if private.exists() or public.exists():
        raise SystemExit(f"init: only half of the anchor key pair exists in {directory}; "
                         "remove the anchor keys volume completely, or restore it")
    anchor.generate_key_pair(directory)
    say(f"anchor signing key created in {directory}")
    return True


def publish_anchor_public_key() -> None:
    """Copy the public half of the anchor key, and nothing else, into ``ANCHOR_PUBLIC_DIR``. The page server mounts that
    directory and not the one with the private key. Done at every start, so an existing deployment gets it too."""
    target = os.environ.get("ANCHOR_PUBLIC_DIR")
    if not target:
        return
    directory = Path(target)
    directory.mkdir(parents=True, exist_ok=True)
    public = anchor._public_path(directory)
    partial = public.with_suffix(".new")
    partial.write_bytes(anchor._public_path(anchor.key_dir()).read_bytes())
    partial.chmod(0o644)
    partial.replace(public)
    say(f"anchor public key copied to {directory} for the page server")


def run_migrations() -> list[str]:
    applied = migrator.migrate(
        config.owner_dsn(), Path(os.environ.get("ADCE_MIGRATIONS_DIR", "migrations")),
        os.environ["APP_PASSWORD"], os.environ["LIFECYCLE_PASSWORD"], os.environ["INGEST_PASSWORD"],
        os.environ["FENCE_PASSWORD"], os.environ["AUDITOR_PASSWORD"], os.environ["DEMO_PASSWORD"])
    say(f"migrations applied: {len(applied)}" if applied else "no pending migrations")
    return applied


def policies_installed() -> bool:
    with psycopg.connect(config.owner_dsn()) as conn:
        return conn.execute("SELECT count(*) FROM consent.policy_version WHERE installed").fetchone()[0] > 0


def database_is_empty() -> bool:
    with psycopg.connect(config.superuser_dsn()) as conn:
        return conn.execute("SELECT count(*) FROM consent.data_principal").fetchone()[0] == 0


def main() -> int:
    problems = check_secrets()
    if problems:
        print("init: refusing to start with these secrets:\n  " + "\n  ".join(problems)
              + "\ninit: create a .env with fresh values first (docs/guides/CONTAINERS.md)", file=sys.stderr)
        return 1
    ensure_consent_manager_keys()
    ensure_anchor_key()
    publish_anchor_public_key()
    wait_for(config.owner_dsn())
    applied = run_migrations()
    if applied or not policies_installed():
        with psycopg.connect(config.owner_dsn()) as conn:
            installed = policy_install.install(conn)
        say(f"policies installed and proved on {len(installed)} tables")
    else:
        say("policies already installed; not reinstalled")
    anchor.provision(config.anchor_admin_uri(), config.anchor_database())
    fence_worker.provision()
    shred.provision(config.anchor_admin_uri(), config.key_database())
    say("anchor store, fence role and key store provisioned")
    if database_is_empty():
        say("database is empty: seeding the default data")
        code = generate.main(["--seed", os.environ.get("SEED", "20261005")])
        if code:
            return code
    else:
        say("database already holds data; not seeded")
    say("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
