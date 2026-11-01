"""Install the enforcement policies rendered from ``semantics``.

Runs as the schema owner after the SQL migrations (``make migrate`` does
both). Policy text lives only in ``semantics.py``: migrations create tables
and turn on forced RLS, and this module owns every policy on schema ``app``.
In one transaction it drops whatever policies exist there, including the
hand-written ones from migration 005, and creates the rendered ones, so no
other session ever sees a governed table without its policy.
"""

import argparse
import sys

import psycopg
from psycopg import sql

from adce.compiler import semantics
from adce.db import config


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


def install(conn: psycopg.Connection) -> list[str]:
    installed = []
    with conn.transaction():
        for table in governed_tables(conn):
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
            conn.execute(read_policy(table))
            installed.append(f"app.{table}")
    return installed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", default=None, help="owner DSN (default: PG_OWNER_DSN)")
    args = parser.parse_args(argv)
    with psycopg.connect(args.dsn or config.owner_dsn()) as conn:
        for table in install(conn):
            print(f"installed policies on {table}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
