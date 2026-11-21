"""The sealing planner (F2, FEATURES_V2.md): turn the analyser's open channels into migration SQL.

    python -m adce.seal.planner                      print the plan for the connected, unsealed database
    python -m adce.seal.planner --write FILE         write it as a migration (migrations/028 was made this way)

For each open channel the analyser reports on the schema as it stands, the planner emits the close:

- **a primary or unique key a session can supply** (``unique-supplyable``): the application role loses its
  INSERT and UPDATE privilege on the key columns. The keys are surrogate identity keys; nothing supplies one
  (the seed loader is the superuser). Where a key were a natural one, rescoping to ``(lineage_id, key)`` is
  the other close, and changes application semantics; the planner does not do it, it reports the key. A
  constraint that must stay global is registered in ``consent.sealed_constraint`` with its reason and is a
  residual one bit per attempt; nothing in this schema needs that, and no constraint trigger for it is built.
- **a foreign key between governed tables** (``fk-unscoped``): the native key stays, because referential
  integrity has to be global (the erasure worker relies on it to keep a parent that another lineage's rows
  still reference). Beside it goes an AFTER trigger that runs as the session, so row security applies to its
  look at the parent, and refuses a reference to a parent the session cannot see with the very error the native
  key gives for a missing parent (same SQLSTATE, message, constraint name and detail form). A reference to a
  parent the session may read still succeeds, so legitimate cross-lineage references are kept. Sessions that
  row security does not apply to (the superuser loading the seed) are not asked.

Every constraint it touches is registered in ``consent.sealed_constraint`` with its class, resolution, reason and
the SQL that undoes it. The undo SQL exists for the tests, which rebuild the v1 schema inside a transaction they
roll back (``unseal_sql``); the application role cannot read it.

The migration is generated, then committed, so the schema stays reproducible and reviewable. Run against a
sealed database the planner finds nothing to do.
"""

import argparse
import sys
from pathlib import Path

import psycopg

from adce.db import config
from adce.seal import analyser

ROLE = analyser.ROLE
TRIGGER_PREFIX = analyser.TRIGGER_PREFIX
FUNCTION_PREFIX = "f2_check_"


def _q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def function_ddl(constraint: str, child: str, column: str, parent_schema: str, parent: str, parent_column: str) -> str:
    """The check for one foreign key, with static SQL so the plan is cached (a dynamic one is planned for every row)."""
    name = f"{FUNCTION_PREFIX}{constraint}"
    return f"""CREATE FUNCTION consent.{name}() RETURNS trigger
LANGUAGE plpgsql
AS $$
-- Runs as the session (SECURITY INVOKER), so row security decides what it can see of {parent_schema}.{parent}.
-- A session row security does not apply to (the superuser loading the seed) is not asked.
BEGIN
  IF NOT pg_catalog.row_security_active('{parent_schema}.{parent}'::regclass) THEN
    RETURN NULL;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM {parent_schema}.{parent} p WHERE p.{parent_column} = NEW.{column}) THEN
    -- The error PostgreSQL's own key gives for a missing parent, in every field a client can read.
    RAISE EXCEPTION USING ERRCODE = 'foreign_key_violation',
      MESSAGE = 'insert or update on table "{child}" violates foreign key constraint "{constraint}"',
      DETAIL = pg_catalog.format('Key ({column})=(%s) is not present in table "{parent}".', NEW.{column}),
      SCHEMA = 'app', TABLE = '{child}', CONSTRAINT = '{constraint}';
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION consent.{name}() FROM PUBLIC;"""


REGISTRY_DDL = """CREATE TABLE consent.sealed_constraint (
  table_name      text NOT NULL,
  constraint_name text NOT NULL,
  class           text NOT NULL,
  resolution      text NOT NULL,
  reason          text NOT NULL,
  undo_sql        text,
  registered_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (table_name, constraint_name)
);
REVOKE ALL ON consent.sealed_constraint FROM PUBLIC;
-- The analyser runs as the application role in the tests; the undo SQL stays out of its reach.
GRANT SELECT (table_name, constraint_name, class, resolution, reason) ON consent.sealed_constraint TO adce_app;"""


def plan(conn: psycopg.Connection) -> dict:
    """The statements and registry rows (with undo SQL) for every open channel."""
    findings = analyser.analyse(conn)
    statements, registry = [], []
    for f in (x for x in findings if x.channel and x.klass == "unique-supplyable"):
        cols = ", ".join(f.columns)
        statements.append(f"REVOKE INSERT ({cols}), UPDATE ({cols}) ON {f.table} FROM {ROLE};")
        registry.append((f.table, f.constraint, "unique-not-supplyable", "closed by privilege",
                         (f"surrogate identity key; {ROLE} has no INSERT or UPDATE privilege on ({cols}), so no session can"
                          " supply a candidate and read whether a hidden row holds it"),
                         f"GRANT INSERT ({cols}), UPDATE ({cols}) ON {f.table} TO {ROLE};"))
    for f in (x for x in findings if x.channel and x.klass == "fk-unscoped"):
        child = f.table.split(".")[1]
        ref_cols = conn.execute(
            "SELECT ARRAY(SELECT a.attname::text FROM unnest(c.confkey) WITH ORDINALITY k(num, ord)"
            " JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.num ORDER BY k.ord)"
            " FROM pg_constraint c WHERE c.conname = %s AND c.conrelid = %s::regclass", (f.constraint, f.table)).fetchone()[0]
        if len(f.columns) != 1 or len(ref_cols) != 1:
            raise RuntimeError(f"{f.constraint}: the planner seals single-column foreign keys; this one has {len(f.columns)}")
        trigger = f"{TRIGGER_PREFIX}{f.constraint}"
        parent_schema, parent = f.references.split(".")
        statements.append(function_ddl(f.constraint, child, f.columns[0], parent_schema, parent, ref_cols[0]))
        statements.append(
            f"CREATE TRIGGER {trigger} AFTER INSERT OR UPDATE OF {f.columns[0]} ON {f.table}\n"
            f"  FOR EACH ROW WHEN (NEW.{f.columns[0]} IS NOT NULL)\n"
            f"  EXECUTE FUNCTION consent.{FUNCTION_PREFIX}{f.constraint}();")
        registry.append((f.table, f.constraint, "fk-rls-checked", "RLS-aware existence check beside the native key",
                         ("the native key stays, so referential integrity is global; the trigger refuses a reference to a parent the"
                          " session cannot see with the error the native key gives for a missing parent, so a hidden parent and a"
                          " missing one are indistinguishable. Deleting a parent still says whether it has children the session"
                          " cannot read: one bit per attempt"),
                         f"DROP TRIGGER {trigger} ON {f.table};"))
    return {"statements": statements, "registry": registry}


def render(conn: psycopg.Connection) -> str:
    p = plan(conn)
    if not p["statements"]:
        return "-- nothing to seal: the analyser reports no open channel\n"
    out = [
        "-- F2: constraint channel sealing (FEATURES_V2.md F2, docs/DECISIONS.md D10).",
        "--",
        "-- Generated by `python -m adce.seal.planner --write` from the analyser's findings on the schema as it was",
        "-- (src/adce/seal/analyser.py), then committed. PostgreSQL does not apply row security to unique and",
        "-- referential-integrity checks, so a session that may write a row could ask whether a row it may not read",
        "-- exists. This closes the channels the analyser found:",
        "--   * the primary keys of the four governed tables: the application role can no longer supply or change them;",
        "--   * the foreign keys between governed tables: an RLS-aware trigger beside each native key refuses a reference",
        "--     to a parent the session cannot see with the native key's own error.",
        "-- What stays, and is recorded: deleting a parent still says whether it has children the session may not read",
        "-- (one bit per attempt; referential integrity has to be global).",
        "",
        REGISTRY_DDL,
        "",
        *p["statements"],
        "",
        "INSERT INTO consent.sealed_constraint (table_name, constraint_name, class, resolution, reason, undo_sql) VALUES",
        ",\n".join(f"  ({_q(t.split('.')[1])}, {_q(c)}, {_q(k)}, {_q(r)}, {_q(w)}, {_q(u) if u else 'NULL'})"
                   for t, c, k, r, w, u in p["registry"]) + ";",
        "",
    ]
    return "\n".join(out)


def unseal_sql(conn: psycopg.Connection | None = None) -> list[str]:
    """The statements that rebuild the v1 schema from the registry. For tests: run inside a transaction that rolls back."""
    def run(c):
        rows = c.execute("SELECT undo_sql FROM consent.sealed_constraint WHERE undo_sql IS NOT NULL"
                         " ORDER BY table_name, constraint_name").fetchall()
        statements = []
        for (undo,) in rows:
            statements += [s.strip() + ";" for s in undo.split(";") if s.strip()]
        return statements
    if conn is not None:
        return run(conn)
    with psycopg.connect(config.owner_dsn()) as own:
        return run(own)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", type=Path, default=None, help="write the migration to this file")
    args = parser.parse_args(argv)
    with psycopg.connect(config.owner_dsn()) as conn:
        text = render(conn)
    if args.write:
        args.write.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {args.write}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
