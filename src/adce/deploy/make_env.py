"""Create a .env with fresh random secrets for the container stack. Standard library only.

    python -m adce.deploy.make_env [path]        (inside a container: docs/guides/CONTAINERS.md)

Writes every password the stack needs, the deployment key (ADCE_KEK) and the erasure pepper,
each random and different, with owner-only permissions. It never prints a value, and it refuses
to overwrite an existing file, because the volumes created from these values keep them: replacing
the file under a running deployment would lock the stack out of its own databases.

The file also sets COMPOSE_FILE, so that a plain `docker compose up -d` starts the whole demonstration.
"""

import os
import secrets
import sys
from pathlib import Path

# Every secret the container stack reads, with the development value the host workflow uses for it.
# The stack refuses to start on any of these development values (adce.deploy.init).
SECRETS = {
    "POSTGRES_PASSWORD": "devsuper",
    "OWNER_PASSWORD": "devpassword",
    "APP_PASSWORD": "devapp",
    "LIFECYCLE_PASSWORD": "devlifecycle",
    "INGEST_PASSWORD": "devingest",
    "FENCE_PASSWORD": "devfence",
    "AUDITOR_PASSWORD": "devauditor",
    "DEMO_PASSWORD": "devdemo",
    "ANCHOR_ADMIN_PASSWORD": "devanchoradmin",
    "ANCHOR_WRITER_PASSWORD": "devanchorwriter",
    "ANCHOR_READER_PASSWORD": "devanchorreader",
    "KEY_SERVICE_PASSWORD": "devkeyservice",
    "ADCE_KEK": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    "ERASURE_PEPPER": "dev-pepper-change-me",
}
PLACEHOLDERS = set(SECRETS.values()) | {"change-me-before-use", "changeme", "password"}
KEK_BYTES = 32  # ADCE_KEK is 32 bytes in hex
# The host ports the compose files publish, with their defaults (docker-compose.yml).
HOST_PORTS = {
    "ADCE_POSTGRES_PORT": 5432,
    "ADCE_MONGO_PORT": 27017,
    "ADCE_ANCHOR_PORT": 27018,
    "ADCE_API_PORT": 8000,
    "ADCE_PGADMIN_PORT": 5050,
}


def new_value(name: str) -> str:
    return secrets.token_hex(KEK_BYTES if name == "ADCE_KEK" else 16)


def render() -> str:
    lines = [
        "# Made by `python -m adce.deploy.make_env`. Never commit this file. Random values, not recoverable if lost:",
        "# the databases keep the passwords below, so do not replace the file under a running deployment.",
        "COMPOSE_PATH_SEPARATOR=,",
        "COMPOSE_FILE=docker-compose.yml,docker/compose.demo.yml",
        "COMPOSE_PROFILES=tools",
        "SEED=20261005",
        "",
        "# Host ports, always on 127.0.0.1. Uncomment one to change it if another program uses the default.",
        "# The demonstration page stays on 8765.",
    ]
    lines += [f"# {name}={port}" for name, port in HOST_PORTS.items()]
    lines += [""]
    lines += [f"{name}={new_value(name)}" for name in SECRETS]
    lines += [
        "",
        "# Opt-in extra addresses for the page server (docs/guides/CADDY.md). Empty: only 127.0.0.1:8765 and localhost:8765.",
        "# Host values are host:port as the browser or the proxy sends them; origins are scheme://host[:port].",
        "ADCE_ALLOWED_HOSTS=",
        "ADCE_ALLOWED_ORIGINS=",
        "",
        "# pgAdmin login for this local deployment. Its password is independently generated.",
        "PGADMIN_DEFAULT_EMAIL=admin@example.com",
        f"PGADMIN_DEFAULT_PASSWORD={new_value('PGADMIN_DEFAULT_PASSWORD')}",
        "",
    ]
    return "\n".join(lines)


def write(path: Path) -> int:
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print(f"{path} already exists; not overwriting it. Delete it yourself to start with new secrets "
              "(and then remove the volumes, which hold the old ones: docs/guides/CONTAINERS.md).", file=sys.stderr)
        return 1
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
        out.write(render())
    try:  # in a container on Linux the file would belong to root: give it to the directory's owner
        stat = path.parent.stat()
        os.chown(path, stat.st_uid, stat.st_gid)
    except (AttributeError, OSError):
        pass
    print(f"wrote {path} with {len(SECRETS) + 1} generated secrets (values are not shown)")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    return write(Path(argv[0] if argv else ".env"))


if __name__ == "__main__":
    sys.exit(main())
