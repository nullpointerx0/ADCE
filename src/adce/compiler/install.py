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
from dataclasses import dataclass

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


class MissingCategory(RuntimeError):
    """Raised instead of installing when a governed table has no data category."""


def table_categories(conn: psycopg.Connection, tables: list[str]) -> dict[str, str]:
    """Each governed table's data category, from ``consent.table_category``.

    Fails closed: a governed table with no category gets no policy rendered,
    and installation refuses as a whole rather than install the others,
    because a table without its category conjunct would be more permissive
    than the specification (FIXES.md item 5)."""
    rows = conn.execute(
        "SELECT table_name, category_code FROM consent.table_category WHERE schema_name = 'app'"
    ).fetchall()
    categories = dict(rows)
    missing = [t for t in tables if t not in categories]
    if missing:
        raise MissingCategory(
            "refusing to install: no consent.table_category row for "
            + ", ".join(f"app.{t}" for t in missing)
        )
    return {t: categories[t] for t in tables}


@dataclass(frozen=True)
class PolicySpec:
    """One policy on one governed table. ``using`` and ``check`` are rendered
    by ``semantics``; ``None`` means the clause is absent."""

    table: str
    name: str
    command: str
    role: str
    using: str | None
    check: str | None

    def ddl(self) -> sql.Composed:
        parts = [
            sql.SQL("CREATE POLICY {} ON {} FOR {} TO {}").format(
                sql.Identifier(self.name),
                sql.Identifier("app", self.table),
                sql.SQL(self.command),
                sql.Identifier(self.role),
            )
        ]
        if self.using is not None:
            parts.append(sql.SQL("USING ({})").format(sql.SQL(self.using)))
        if self.check is not None:
            parts.append(sql.SQL("WITH CHECK ({})").format(sql.SQL(self.check)))
        return sql.SQL(" ").join(parts)


def policy_specs(table: str, category: str) -> list[PolicySpec]:
    """Every policy a governed table in data category ``category`` carries.

    Writes by adce_app are held to the read predicate (DECISIONS.md D1, FIXES.md
    item 2), and inserts to the create predicate, which also requires the new
    row's evidence tag to be the lineage's ACTIVE artefact. UPDATE needs both
    clauses, or a row could be moved out of a visible lineage into one the
    session may not see. The tags and collected_at are not updatable by
    adce_app at all (column privileges, migration 009).
    """
    row = f"app.{table}"
    read = semantics.authorises_read_sql(row, category)
    create = semantics.authorises_create_sql(row, category)
    erasable = semantics.erasable_sql(row, category)
    return [
        PolicySpec(table, f"{table}_consent", "SELECT", "adce_app", read, None),
        PolicySpec(table, f"{table}_app_insert", "INSERT", "adce_app", None, create),
        PolicySpec(table, f"{table}_app_update", "UPDATE", "adce_app", read, read),
        PolicySpec(table, f"{table}_app_delete", "DELETE", "adce_app", read, None),
        # PostgreSQL applies SELECT policies to a DELETE whose WHERE reads a
        # column, so a DELETE policy alone could target nothing (DECISIONS.md
        # D1, amended 2026-11-01). The role's column grants keep it from
        # reading anything but the key, lineage_id and collected_at.
        PolicySpec(table, f"{table}_lifecycle_select", "SELECT", "adce_lifecycle", erasable, None),
        PolicySpec(table, f"{table}_lifecycle_delete", "DELETE", "adce_lifecycle", erasable, None),
    ]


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
    categories = table_categories(conn, tables)
    policies = {table: policy_specs(table, categories[table]) for table in tables}
    # Verify everything before touching anything, so a refusal changes nothing.
    for table, specs in policies.items():
        for spec in specs:
            verify(table, spec.ddl(), allow_unverified_pre_m6=allow_unverified_pre_m6)
    if allow_unverified_pre_m6:
        # Every time, so the bypass can never be silently in effect, for
        # example during a benchmark run (DECISIONS.md D8).
        log.warning(
            "installing %d UNVERIFIED policies (--pre-m6-unverified) on %s;"
            " no faithfulness verification has run",
            sum(len(specs) for specs in policies.values()),
            ", ".join(f"app.{t}" for t in policies),
        )

    installed = []
    with conn.transaction():
        for table, specs in policies.items():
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
            for spec in specs:
                conn.execute(spec.ddl())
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
        except (UnverifiedPolicy, MissingCategory) as exc:
            print(f"install refused: {exc}", file=sys.stderr)
            return 1
        for table in installed:
            print(f"installed policies on {table}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
