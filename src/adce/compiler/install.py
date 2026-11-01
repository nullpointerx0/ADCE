"""Install the enforcement policies rendered from ``semantics``.

Runs as the schema owner after the SQL migrations (``make migrate`` does
both). Policy text lives only in ``semantics.py``: migrations create tables
and turn on forced RLS, and this module owns every policy on schema ``app``.
In one transaction it drops whatever policies exist there, including the
hand-written ones from migration 005, and creates the rendered ones, so no
other session ever sees a governed table without its policy.

Every policy must be verified before it is installed (DECISIONS.md D8,
POLICY_COMPILER.md section 8). Verification arrives with M6; until then
``verify`` always refuses, so installing is a hard failure unless the caller
passes the one bypass, ``allow_unverified_pre_m6`` (``--pre-m6-unverified``
on the command line). Only ``make migrate`` and the guard's own tests may
use it, tests/unit/test_install_guard.py enforces that, and both uses are
removed when M6 lands.

Installation is not an online operation: DROP POLICY and CREATE POLICY take
ACCESS EXCLUSIVE on each governed table (ARCHITECTURE.md section 4).
"""

import argparse
import logging
import sys

import psycopg
from psycopg import sql

from adce.compiler import semantics
from adce.db import config

# Named explicitly: run with -m, __name__ would be "__main__".
log = logging.getLogger("adce.compiler.install")


def governed_tables(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        """
        SELECT c.relname FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p')
        ORDER BY c.relname
        """
    ).fetchall()
    return [r[0] for r in rows]


def read_policy(table: str) -> sql.Composed:
    return sql.SQL("CREATE POLICY {} ON {} FOR SELECT TO adce_app USING ({})").format(
        sql.Identifier(f"{table}_consent"),
        sql.Identifier("app", table),
        sql.SQL(semantics.authorised_sql(f"app.{table}")),
    )


class UnverifiedPolicy(RuntimeError):
    """Raised instead of installing a policy that has not been verified."""


def verify(table: str, policy: sql.Composed, *, allow_unverified_pre_m6: bool) -> None:
    """Refuse ``policy`` unless it is proven faithful. Unimplemented until M6."""
    if allow_unverified_pre_m6:
        return
    raise UnverifiedPolicy(
        f"refusing to install the policy on app.{table}: verification is not implemented"
        " until M6, and an unverified policy is never installed (DECISIONS.md D8)."
        " Before M6 only, make migrate passes --pre-m6-unverified."
    )


def install(conn: psycopg.Connection, *, allow_unverified_pre_m6: bool = False) -> list[str]:
    tables = governed_tables(conn)
    policies = {table: read_policy(table) for table in tables}
    # Verify everything before touching anything, so a refusal changes nothing.
    for table, policy in policies.items():
        verify(table, policy, allow_unverified_pre_m6=allow_unverified_pre_m6)
    if allow_unverified_pre_m6:
        # Every time, so the bypass can never be silently in effect, for
        # example during a benchmark run (DECISIONS.md D8).
        log.warning(
            "installing %d UNVERIFIED policies (--pre-m6-unverified) on %s;"
            " no faithfulness verification has run",
            len(policies),
            ", ".join(f"app.{t}" for t in policies),
        )

    installed = []
    with conn.transaction():
        for table, policy in policies.items():
            existing = conn.execute(
                "SELECT polname FROM pg_policy WHERE polrelid = %s::regclass",
                (f"app.{table}",),
            ).fetchall()
            for (name,) in existing:
                conn.execute(
                    sql.SQL("DROP POLICY {} ON {}").format(
                        sql.Identifier(name), sql.Identifier("app", table)
                    )
                )
            conn.execute(policy)
            installed.append(f"app.{table}")
    return installed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", default=None, help="owner DSN (default: PG_OWNER_DSN)")
    parser.add_argument(
        "--pre-m6-unverified",
        action="store_true",
        help="install without verification; permitted before M6 only (DECISIONS.md D8)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(levelname)s %(name)s: %(message)s")
    with psycopg.connect(args.dsn or config.owner_dsn()) as conn:
        try:
            installed = install(conn, allow_unverified_pre_m6=args.pre_m6_unverified)
        except UnverifiedPolicy as exc:
            print(f"install refused: {exc}", file=sys.stderr)
            return 1
        for table in installed:
            print(f"installed policies on {table}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
