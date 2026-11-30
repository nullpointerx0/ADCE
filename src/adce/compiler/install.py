# Flow: after migrations and before the application enforces consent.
# Reads: app table metadata, categories and policies stored in PostgreSQL.
# Writes: installs policies and records policy and verification results.
# Security: a failed or unknown proof prevents the policy set from being installed.
# Demo: The verifier and Live database state.
"""Install the enforcement policies rendered from ``semantics``, and prove them.

Runs as the schema owner after the SQL migrations (``make migrate`` does
both). Policy text lives only in ``semantics.py``: migrations create tables
and turn on forced RLS, and this module owns every policy on schema ``app``.

In one transaction it drops whatever policies exist on schema ``app``,
creates the rendered ones, reads them back from ``pg_policy`` as PostgreSQL
stores them, and proves them faithful to the specification with
``adce.verifier`` (DECISIONS.md D8, POLICY_COMPILER.md section 8). It commits
only if every clause on every governed table is ``FAITHFUL``; otherwise it
rolls back, so the policies already in force stay, and records the refused
attempt. Either way each policy gets a ``consent.policy_version`` row and a
``consent.verification_result`` row, which ``/v1/health`` counts.

Proving the text read back from ``pg_policy``, not the text sent, is the
round trip: what is proven is what the database enforces.

Installation is not an online operation: DROP POLICY and CREATE POLICY take
ACCESS EXCLUSIVE on each governed table, held until the proof finishes
(ARCHITECTURE.md section 4).
"""

import argparse
import hashlib
import logging
import sys
from dataclasses import dataclass

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from adce.compiler import semantics
from adce.db import config
from adce.verifier import sqlexpr
from adce.verifier import verify as verifier

# Named explicitly: run with -m, __name__ would be "__main__".
log = logging.getLogger("adce.compiler.install")


# Find actual app tables so installing policies does not rely on a hard-coded table list.
def governed_tables(conn: psycopg.Connection) -> list[str]:
    """Take a PostgreSQL connection and return app table names from the catalog. It reads metadata,
    writes nothing and propagates database errors."""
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
    """Raised instead of installing when a governed table has no data category.

    Viva: Signals that an app table lacks a registered category. Installation refuses instead of
    omitting a consent check."""


def table_categories(conn: psycopg.Connection, tables: list[str]) -> dict[str, str]:
    """Each governed table's data category, from ``consent.table_category``.

    Fails closed: a governed table with no category gets no policy rendered,
    and installation refuses as a whole rather than install the others,
    because a table without its category conjunct would be more permissive
    than the specification (FIXES.md item 5).

    Viva: Take a connection and table names; read category mappings from PostgreSQL. Return a table-
    to-category dictionary or raise MissingCategory. It writes nothing."""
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
    by ``semantics``; ``None`` means the clause is absent.

    Viva: Holds one table, role, command and its USING and WITH CHECK SQL. Constructing it does not
    query or change a database."""

    table: str
    name: str
    command: str
    role: str
    using: str | None
    check: str | None

    def ddl(self) -> sql.Composed:
        """Return a safely composed CREATE POLICY statement for this specification. It does not execute
        SQL or change a database."""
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


# Choose separate policies for the application, auditor and erasure roles.
def policy_specs(table: str, category: str) -> list[PolicySpec]:
    """Every policy a governed table in data category ``category`` carries.

    Writes by adce_app are held to the read predicate (DECISIONS.md D1, FIXES.md
    item 2), and inserts to the create predicate, which also requires the new
    row's evidence tag to be the lineage's ACTIVE artefact. UPDATE needs both
    clauses, or a row could be moved out of a visible lineage into one the
    session may not see. The tags and collected_at are not updatable by
    adce_app at all (column privileges, migration 009).

    Viva: Take a table and category and return policy specifications for application, auditor and
    lifecycle roles. It builds SQL only and writes nothing."""
    row = f"app.{table}"
    read = semantics.authorises_read_sql(row, category)
    create = semantics.authorises_create_sql(row, category)
    erasable = semantics.erasable_sql(row, category)
    as_of = semantics.authorises_read_as_of_sql(row, category)
    return [
        PolicySpec(table, f"{table}_consent", "SELECT", "adce_app", read, None),
        PolicySpec(table, f"{table}_app_insert", "INSERT", "adce_app", None, create),
        PolicySpec(table, f"{table}_app_update", "UPDATE", "adce_app", read, read),
        PolicySpec(table, f"{table}_app_delete", "DELETE", "adce_app", read, None),
        # F5: the auditor reads the past through the same predicate over the history, at app.as_of. SELECT only.
        PolicySpec(table, f"{table}_auditor_select", "SELECT", "adce_auditor", as_of, None),
        # PostgreSQL applies SELECT policies to a DELETE whose WHERE reads a
        # column, so a DELETE policy alone could target nothing (DECISIONS.md
        # D1, amended 2026-11-01). The role's column grants keep it from
        # reading anything but the key, lineage_id and collected_at.
        PolicySpec(table, f"{table}_lifecycle_select", "SELECT", "adce_lifecycle", erasable, None),
        PolicySpec(table, f"{table}_lifecycle_delete", "DELETE", "adce_lifecycle", erasable, None),
    ]


class Refused(RuntimeError):
    """Raised when a rendered policy set does not verify; nothing is installed.

    Viva: Carries verification reports when policy installation is refused. The caller rolls back
    the attempted policy changes."""

    def __init__(self, message: str, reports):
        super().__init__(message)
        self.reports = reports


def _policy_rows(conn, reports, installed: bool):
    """One policy_version and one verification_result row per policy."""
    for report in reports:
        for name, policy in report.policies.items():
            outcome, clauses = report.policy_outcome(name)
            worst = max(clauses, key=lambda c: verifier.SEVERITY[c.outcome]) if clauses else None
            stored = "\n".join(f"{k}: {v}" for k, v in (("USING", policy.using),
                                                         ("WITH CHECK", policy.check)) if v)
            ir = {
                "using": policy.using,
                "with_check": policy.check,
                "using_tree": sqlexpr.to_json(sqlexpr.parse(policy.using)) if policy.using else None,
                "with_check_tree": sqlexpr.to_json(sqlexpr.parse(policy.check)) if policy.check else None,
                "text_sha256": hashlib.sha256(stored.encode()).hexdigest(),
                "solver": verifier.solver_version(),
                "timeout_ms": verifier.DEFAULT_TIMEOUT_MS,
                "clauses": [{"role": c.role, "command": c.command, "clause": c.clause,
                             "property": c.prop, "outcome": c.outcome, "over": c.over,
                             "under": c.under, "solver_ms": c.solver_ms, "reason": c.reason}
                            for c in clauses],
            }
            policy_id = conn.execute(
                "INSERT INTO consent.policy_version (table_name, policy_name, predicate_sql,"
                " policy_ir, installed) VALUES (%s, %s, %s, %s, %s) RETURNING policy_id",
                (f"app.{report.table}", name, stored, Jsonb(ir), installed),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO consent.verification_result (policy_id, outcome, counterexample,"
                " solver_ms) VALUES (%s, %s, %s, %s)",
                (policy_id, outcome,
                 Jsonb(worst.counterexample) if worst and worst.counterexample else None,
                 sum(c.solver_ms for c in clauses)),
            )


# Install and verify together; a refused proof must not leave a partial policy set.
def install(conn: psycopg.Connection, *, timeout_ms: int | None = None, render=None,
            rlimit: int | None = None) -> list[str]:
    """Install, prove and record. ``render`` replaces ``policy_specs`` for
    tests and the mutation harness; installation itself never takes a
    shortcut.

    Viva: Take an owner connection and optional test controls. Install policies and prove them in a
    transaction; return installed tables or raise Refused. A refused attempt is recorded after
    rollback, so it is not mistaken for an installed policy."""
    render = render or policy_specs
    timeout_ms = timeout_ms or verifier.DEFAULT_TIMEOUT_MS
    tables = governed_tables(conn)
    categories = table_categories(conn, tables)
    policies = {table: render(table, categories[table]) for table in tables}

    installed = []
    try:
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
            reports = verifier.verify_all(conn, timeout_ms, rlimit)
            if not verifier.all_faithful(reports):
                raise Refused(_refusal_message(reports), reports)
            conn.execute("UPDATE consent.policy_version SET installed = false WHERE installed")
            _policy_rows(conn, reports, installed=True)
    except Refused as refused:
        # The transaction above rolled back; the refused attempt is recorded
        # on its own so that /v1/health can count it.
        with conn.transaction():
            _policy_rows(conn, refused.reports, installed=False)
        raise
    return installed


def _refusal_message(reports) -> str:
    bad = [f"app.{r.table} {c.role} {c.command} {c.clause}: {c.outcome}"
           + (f" ({c.reason})" if c.reason else "")
           for r in reports for c in r.clauses if c.outcome != verifier.FAITHFUL]
    return "refusing to install: " + "; ".join(bad)


def main(argv: list[str] | None = None) -> int:
    """Take command-line arguments, open an owner connection and install policies. Return an exit code
    and print the result; it can change PostgreSQL policies and verification records."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", default=None, help="owner DSN (default: PG_OWNER_DSN)")
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(levelname)s %(name)s: %(message)s")
    with psycopg.connect(args.dsn or config.owner_dsn()) as conn:
        try:
            installed = install(conn)
        except (Refused, MissingCategory, verifier.assumptions.AssumptionNotEnforced) as exc:
            print(f"install refused: {exc}", file=sys.stderr)
            return 1
        rows = conn.execute(
            "SELECT count(*), sum(r.solver_ms) FROM consent.policy_version p"
            " JOIN consent.verification_result r USING (policy_id)"
            " WHERE p.installed AND r.outcome = 'FAITHFUL'").fetchone()
        for table in installed:
            print(f"installed policies on {table}")
        print(f"verified {rows[0]} policies FAITHFUL with {verifier.solver_version()}"
              f" ({rows[1]} ms of solver time)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
