"""The database describing itself: read-only catalog queries, no claims.

    python -u demo/catalog.py           summary, with app.txn's policy text in full
    python -u demo/catalog.py --all     every policy's text
"""

import subprocess
import sys
import textwrap
from pathlib import Path

import psycopg

from adce.db import config

ROOT = Path(__file__).resolve().parents[1]
RULE = "=" * 78

QUERIES = [
    ("Policies in schema app (pg_policies)",
     ("SELECT tablename, policyname, cmd, roles::text FROM pg_policies"
     " WHERE schemaname = 'app' ORDER BY 1, 2")),
    ("Row-level security enabled and forced on every governed table (pg_class)",
     ("SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class"
     " WHERE relnamespace = 'app'::regnamespace AND relkind = 'r' ORDER BY 1")),
    ("The runtime roles (pg_roles)",
     ("SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles"
     " WHERE rolname IN ('adce_app', 'adce_lifecycle', 'adce_owner') ORDER BY 1")),
    ("Who owns the governed tables",
     "SELECT tablename, tableowner FROM pg_tables WHERE schemaname = 'app' ORDER BY 1"),
    ("adce_app's privileges on the row tags and collected_at",
     ("SELECT c.relname AS table, a.attname AS column,"
     " has_column_privilege('adce_app', c.oid, a.attnum, 'UPDATE') AS can_update,"
     " has_column_privilege('adce_app', c.oid, a.attnum, 'INSERT') AS can_insert"
     " FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid"
     " WHERE c.relnamespace = 'app'::regnamespace AND c.relkind = 'r'"
     " AND a.attname IN ('artefact_id', 'lineage_id', 'collected_at') ORDER BY 1, 2")),
    ("Can a runtime role change a setting inside a statement (set_config)?",
     ("SELECT r AS role, has_function_privilege(r,"
     " 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE') AS can_execute"
     " FROM unnest(ARRAY['adce_app', 'adce_lifecycle']) r")),
]


def table(cur, statement):
    cur.execute(statement)
    names = [d.name for d in cur.description]
    rows = [[("" if v is None else str(v)) for v in r] for r in cur.fetchall()]
    widths = [max(len(n), *(len(r[i]) for r in rows)) for i, n in enumerate(names)]
    print("  " + "  ".join(n.ljust(w) for n, w in zip(names, widths, strict=True)))
    for r in rows:
        print("  " + "  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)))
    print(f"  ({len(rows)} rows)")


def main():
    every = "--all" in sys.argv
    with psycopg.connect(config.app_dsn(), autocommit=True) as conn, conn.cursor() as cur:
        who = cur.execute("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles"
                          " WHERE rolname = current_user").fetchone()
        print(f"Connected as {who[0]}: rolsuper={who[1]}, rolbypassrls={who[2]}."
              " Every query below is read-only.")
        for title, statement in QUERIES:
            print(f"\n{RULE}\n{title}\n{RULE}\n  sql: {statement}\n")
            table(cur, statement)
        where = "" if every else " AND tablename = 'txn'"
        print(f"\n{RULE}\nPolicy text{'' if every else ' for app.txn (--all for every table)'}"
              f"\n{RULE}")
        for name, cmd, qual, check in cur.execute(
                "SELECT policyname, cmd, qual, with_check FROM pg_policies"
                f" WHERE schemaname = 'app'{where} ORDER BY tablename, policyname"):
            print(f"\n  {name} ({cmd})")
            for label, text in (("USING", qual), ("WITH CHECK", check)):
                if text:
                    print(textwrap.indent(textwrap.fill(f"{label} {text}", 74), "    "))
    # The demo branch never touches the system: an empty diff against main.
    for command in ("git branch --show-current", "git log --oneline -8 main",
                    "git status --short --branch",
                    "git diff --stat main -- src migrations tests"):
        print(f"\n{RULE}\n$ {command}\n{RULE}")
        print(subprocess.run(command.split(), check=False, cwd=ROOT, capture_output=True,
                             text=True).stdout.rstrip() or "  (clean)")


if __name__ == "__main__":
    main()
