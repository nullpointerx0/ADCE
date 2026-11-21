"""The constraint channel analyser (F2, FEATURES_V2.md).

    python -m adce.seal.analyser            print every constraint on a governed table, classified
    python -m adce.seal.analyser check      invariant checks 9 and 10: exit 1 if a channel is open, a
                                            unique constraint is neither lineage-prefixed nor registered,
                                            or a sealing trigger function writes or returns a value

PostgreSQL does not apply row security to unique and referential-integrity checks. A session that may
write a row can use them to ask whether a row it may not read exists. The analyser reads ``pg_constraint``,
``pg_index``, ``pg_attribute`` and the grants, and for each constraint touching a governed table (schema
``app``) says whether a session of the application role can probe through it:

- **unique and primary keys.** Lineage-prefixed (the first column is ``lineage_id``): the oracle answers
  only about rows of the session's own lineage. Otherwise a probe needs the session to supply the key: an
  INSERT privilege on a key column (``OVERRIDING SYSTEM VALUE`` overrides GENERATED ALWAYS), or an UPDATE
  privilege on one that is not GENERATED ALWAYS. If it cannot, the key is "not supplyable" and there is no
  channel. A key that is supplyable and not registered in ``consent.sealed_constraint`` is an open channel;
  registered, it is kept global on purpose, with its reason, and counts as a residual one bit per attempt.
- **foreign keys between governed tables.** Native key plus an RLS-aware check beside it (a trigger named
  ``zz_f2_<constraint>``): a reference to a parent the session cannot see fails exactly as a reference to no
  parent does, so inserting probes nothing. Composite with ``lineage_id`` on both sides would also seal it
  (not used: the project supports a child referencing a parent of another lineage the session can see).
  Anything else is an open channel. Either way the delete direction stays: deleting a parent says whether it
  has children the session may not read, one bit per attempt, because referential integrity has to be global.
- **foreign keys from a governed table into a table the role can read** (SELECT, no row security): the
  referenced row's existence is already readable, so nothing is revealed.
- **check constraints** read only the row they guard.

Timing is out of scope. The analyser is evidence about constraints, not part of the faithfulness proof.
"""

import argparse
import sys
from dataclasses import dataclass

import psycopg

from adce.db import config

ROLE = "adce_app"
GOVERNED_SCHEMA = "app"
# The planner names the RLS-aware reference check beside a foreign key TRIGGER_PREFIX + constraint name.
TRIGGER_PREFIX = "zz_f2_"

CONSTRAINTS = """
SELECT n.nspname || '.' || t.relname, c.conname, c.contype::text,
       ARRAY(SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY k(num, ord)
             JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.num ORDER BY k.ord),
       rn.nspname || '.' || rt.relname,
       ARRAY(SELECT a.attname::text FROM unnest(c.confkey) WITH ORDINALITY k(num, ord)
             JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.num ORDER BY k.ord),
       coalesce(rt.relrowsecurity, false)
FROM pg_constraint c
JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n ON n.oid = t.relnamespace
LEFT JOIN pg_class rt ON rt.oid = c.confrelid LEFT JOIN pg_namespace rn ON rn.oid = rt.relnamespace
WHERE n.nspname = %s AND c.contype IN ('p', 'u', 'f', 'c')
ORDER BY 1, 3, 2
"""


@dataclass(frozen=True)
class Finding:
    table: str
    constraint: str
    kind: str
    columns: tuple
    references: str | None
    klass: str
    channel: bool       # open: a session of the application role can probe hidden rows through it
    residual_bit: bool  # one bit per attempt that stays (global referential integrity, a kept-global key)
    reason: str


def _supplyable(conn, role, table, column) -> bool:
    insert = conn.execute("SELECT has_column_privilege(%s, %s, %s, 'INSERT')", (role, table, column)).fetchone()[0]
    update = conn.execute("SELECT has_column_privilege(%s, %s, %s, 'UPDATE')", (role, table, column)).fetchone()[0]
    identity = conn.execute(
        "SELECT a.attidentity FROM pg_attribute a WHERE a.attrelid = %s::regclass AND a.attname = %s",
        (table, column)).fetchone()[0]
    return bool(insert or (update and identity != "a"))


def _registered(conn) -> dict:
    exists = conn.execute("SELECT to_regclass('consent.sealed_constraint')").fetchone()[0]
    if exists is None:
        return {}
    return {(f"{GOVERNED_SCHEMA}.{t}", c): (cls, res, why) for t, c, cls, res, why in conn.execute(
        "SELECT table_name, constraint_name, class, resolution, reason FROM consent.sealed_constraint")}


def analyse(conn: psycopg.Connection, role: str = ROLE) -> list[Finding]:
    registered = _registered(conn)
    rows = conn.execute(CONSTRAINTS, (GOVERNED_SCHEMA,)).fetchall()
    keys_of = {}
    for table, name, kind, cols, *_ in rows:
        if kind in ("p", "u"):
            keys_of.setdefault(table, []).append((name, tuple(cols)))
    findings = []
    for table, name, kind, cols, ref_table, ref_cols, ref_rls in rows:
        cols = tuple(cols)
        if kind == "c":
            findings.append(Finding(table, name, "check", cols, None, "row-local-check", False, False,
                                    "reads only the row it guards"))
        elif kind in ("p", "u"):
            label = "primary key" if kind == "p" else "unique"
            others = [k for n2, k in keys_of[table] if n2 != name]
            implied = any(set(k) < set(cols) for k in others) and "lineage_id" in cols
            if cols[0] == "lineage_id" or implied:
                findings.append(Finding(table, name, label, cols, None, "unique-lineage-scoped-or-implied", False, False,
                                        "lineage-prefixed, or implied by a key that is not supplyable"))
            elif not any(_supplyable(conn, role, table, c) for c in cols):
                findings.append(Finding(table, name, label, cols, None, "unique-not-supplyable", False, False,
                                        f"{role} has no INSERT or UPDATE privilege that lets a session supply this key"))
            elif registered.get((table, name), ("",))[0] == "kept-global":
                findings.append(Finding(table, name, label, cols, None, "unique-registered-global", False, True,
                                        f"kept global on purpose: {registered[(table, name)][2]}"))
            else:
                findings.append(Finding(table, name, label, cols, None, "unique-supplyable", True, False,
                                        f"a session of {role} can supply a candidate and read the outcome"))
        else:
            governed_parent = ref_table.startswith(f"{GOVERNED_SCHEMA}.")
            if governed_parent:
                scoped = "lineage_id" in cols and "lineage_id" in ref_cols and cols.index("lineage_id") == ref_cols.index("lineage_id")
                checked = conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = %s::regclass AND tgname = %s AND NOT tgisinternal)",
                    (table, TRIGGER_PREFIX + name)).fetchone()[0]
                if checked:
                    findings.append(Finding(table, name, "foreign key", cols, ref_table, "fk-rls-checked", False, True,
                                            "an RLS-aware existence check beside the native key refuses a reference to a parent the"
                                            " session cannot see with the native error; deleting a parent still says whether it has"
                                            " children the session cannot read (one bit)"))
                elif scoped:
                    findings.append(Finding(table, name, "foreign key", cols, ref_table, "fk-lineage-composite", False, True,
                                            "includes lineage_id on both sides: a reference to another lineage fails as a"
                                            " reference to nothing does; deleting a parent still says whether it has children"
                                            " the session cannot read (one bit)"))
                else:
                    findings.append(Finding(table, name, "foreign key", cols, ref_table, "fk-unscoped", True, True,
                                            "a reference to a row of another lineage succeeds when the row exists: an oracle"))
            else:
                readable = conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, ref_table)).fetchone()[0]
                if readable and not ref_rls:
                    findings.append(Finding(table, name, "foreign key", cols, ref_table, "fk-references-readable-table",
                                            False, False, f"{role} can already read {ref_table}"))
                else:
                    findings.append(Finding(table, name, "foreign key", cols, ref_table, "fk-references-hidden-table",
                                            True, False, f"{role} cannot read {ref_table}, so the key reveals its rows"))
    return findings


def check9(conn: psycopg.Connection, role: str = ROLE) -> list[str]:
    """The invariant. Empty when sealed; otherwise one line per problem (a build failure)."""
    registered = _registered(conn)
    problems = []
    for f in analyse(conn, role):
        if f.channel:
            problems.append(f"{f.table}.{f.constraint}: open channel ({f.klass}): {f.reason}")
        if f.kind in ("primary key", "unique") and f.columns[0] != "lineage_id" and (f.table, f.constraint) not in registered:
            problems.append(f"{f.table}.{f.constraint}: a unique constraint that is neither lineage-prefixed nor registered"
                            " in consent.sealed_constraint")
    return sorted(set(problems))


def check10(conn: psycopg.Connection) -> list[str]:
    """Invariant check 10: the sealing trigger functions on governed tables return ``trigger`` and write nothing.

    Crude on purpose (TESTING_V2.md): it reads ``pg_proc.prosrc`` for INSERT, UPDATE and DELETE, which these
    functions, whose only effect is to raise or not raise, have no reason to contain.
    """
    problems = []
    rows = conn.execute(
        """SELECT t.tgrelid::regclass::text, t.tgname, p.proname, p.prorettype::regtype::text, p.prosrc
           FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
           WHERE NOT t.tgisinternal AND t.tgname LIKE %s AND t.tgrelid::regclass::text LIKE %s""",
        (TRIGGER_PREFIX + "%", GOVERNED_SCHEMA + ".%")).fetchall()
    for table, trigger, function, returns, source in rows:
        if returns != "trigger":
            problems.append(f"{table}.{trigger}: function {function} returns {returns}, not trigger")
        for word in ("INSERT", "UPDATE", "DELETE"):
            if word in source.upper().replace("INSERT OR UPDATE", ""):
                problems.append(f"{table}.{trigger}: function {function} contains {word}")
    return problems


def main_exit_code(conn: psycopg.Connection) -> int:
    return 1 if (check9(conn) or check10(conn)) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", nargs="?", default="report", choices=("report", "check"))
    args = parser.parse_args(argv)
    with psycopg.connect(config.owner_dsn()) as conn:
        if args.command == "check":
            problems = check9(conn) + check10(conn)
            for line in problems:
                print(line)
            print("constraint channels: sealed" if not problems else f"constraint channels: {len(problems)} problem(s)")
            return 1 if problems else 0
        for f in analyse(conn):
            flags = ("OPEN " if f.channel else "") + ("one-bit " if f.residual_bit else "")
            print(f"{f.table:22} {f.constraint:42} {f.kind:12} {f.klass:34} {flags}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
