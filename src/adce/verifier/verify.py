# Flow: enforcement checks before a generated policy can be accepted.
# Reads: PostgreSQL policy, column and constraint metadata.
# Writes: verification functions return reports; the installer records the results.
# Security: compares the stored policy with an independently written specification.
# Demo: The verifier.
"""Prove the installed policies faithful to the specification (POLICY_COMPILER.md).

For each governed table, the verifier reads every policy back from
``pg_policy`` as PostgreSQL stores it, parses it (``sqlexpr``), encodes it
(``encode``) and compares it with the specification (``spec``) under the
schema's assumptions (``assumptions``). The comparison is per role, command
and clause, on the *effective* predicate: PostgreSQL admits a row when any
permissive policy that applies admits it and every restrictive one does, so
an extra policy is part of what is proven, not something beside it.

Two checks per clause, reported separately:

- ``OVER_PERMISSIVE``: some state satisfies the policy but not the
  specification. A security failure.
- ``UNDER_PERMISSIVE``: some state satisfies the specification but not the
  policy. A correctness failure.

Both unsatisfiable is ``FAITHFUL``. A solver result of unknown (timeout or
incompleteness) is ``UNKNOWN`` and is never a pass. SQL the encoder cannot
give a meaning to is reported as ``UNKNOWN`` with the reason, for the same
reason: the verifier does not guess.
"""

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field

import psycopg
import z3

from adce.db import config
from adce.verifier import assumptions, counterexample, encode, spec, sqlexpr

FAITHFUL, OVER, UNDER, UNKNOWN = "FAITHFUL", "OVER_PERMISSIVE", "UNDER_PERMISSIVE", "UNKNOWN"
SEVERITY = {FAITHFUL: 0, UNKNOWN: 1, UNDER: 2, OVER: 3}
DEFAULT_TIMEOUT_MS = int(float(os.environ.get("SOLVER_TIMEOUT_SECONDS", "30")) * 1000)

COMMANDS = {"r": "SELECT", "a": "INSERT", "w": "UPDATE", "d": "DELETE", "*": "ALL"}
# What each role may do with each command, as a property of spec.PROPERTIES.
# A clause not listed must admit nothing: a policy granting it is unexpected.
EXPECTED = {
    ("adce_app", "SELECT", "USING"): "read",
    ("adce_app", "INSERT", "WITH CHECK"): "create",
    ("adce_app", "UPDATE", "USING"): "read",
    ("adce_app", "UPDATE", "WITH CHECK"): "read",
    ("adce_app", "DELETE", "USING"): "read",
    ("adce_auditor", "SELECT", "USING"): "read_as_of",
    ("adce_lifecycle", "SELECT", "USING"): "erasable",
    ("adce_lifecycle", "DELETE", "USING"): "erasable",
}
CLAUSES = {"SELECT": ("USING",), "INSERT": ("WITH CHECK",), "UPDATE": ("USING", "WITH CHECK"),
           "DELETE": ("USING",)}

POLICIES = """
SELECT p.polname, p.polcmd, p.polpermissive,
       pg_get_expr(p.polqual, p.polrelid), pg_get_expr(p.polwithcheck, p.polrelid),
       ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r) END
             FROM unnest(p.polroles) AS r)
FROM pg_policy p WHERE p.polrelid = %s::regclass ORDER BY p.polname
"""
COLUMNS = """
SELECT table_name, column_name, data_type, is_nullable = 'YES'
FROM information_schema.columns
WHERE (table_schema = 'consent' AND table_name = ANY(%s)) OR (table_schema = 'app' AND table_name = %s)
"""


@dataclass
class Policy:
    """Holds a policy read from the PostgreSQL catalog, including its role and clauses. The data object
    itself does not access a database."""
    name: str
    command: str
    permissive: bool
    using: str | None
    check: str | None
    roles: list


@dataclass
class ClauseResult:
    """Holds one proof outcome, solver results and optional counterexample. Constructing it has no
    database effect."""
    table: str
    role: str
    command: str
    clause: str
    prop: str  # spec property, or "none" when the clause must admit nothing
    policies: list  # names of the policies combined into this clause
    outcome: str
    over: str  # solver result of the over-permissive check: sat, unsat, unknown
    under: str
    solver_ms: int
    reason: str = ""
    counterexample: dict | None = None


@dataclass
class TableReport:
    """Collects policy and clause results for one governed table. Constructing it has no database effect."""
    table: str
    category: str
    clauses: list = field(default_factory=list)
    policies: dict = field(default_factory=dict)  # name -> Policy
    solver_ms: int = 0

    def policy_outcome(self, name: str) -> tuple[str, list]:
        """Take a policy name and return its worst clause outcome and matching clauses. Return UNKNOWN
        when none match. It reads only this in-memory report."""
        mine = [c for c in self.clauses if name in c.policies]
        if not mine:
            return UNKNOWN, []
        worst = max(mine, key=lambda c: SEVERITY[c.outcome])
        return worst.outcome, mine


def load_policies(conn, table: str) -> list[Policy]:
    """Take a connection and table; read stored policies from the PostgreSQL catalog and return Policy
    objects. It writes nothing and can propagate database errors."""
    rows = conn.execute(POLICIES, (f"app.{table}",)).fetchall()
    return [Policy(n, COMMANDS[c], perm, u, ch, list(roles)) for n, c, perm, u, ch, roles in rows]


def load_columns(conn, table: str) -> dict:
    """Take a connection and table; read column types and nullability for the proof. Return metadata
    without writing database rows."""
    columns: dict = {}
    for t, c, data_type, nullable in conn.execute(COLUMNS, (list(encode.CONSENT_TABLES), table)):
        columns.setdefault(t, {})[c] = (data_type, nullable)
    return columns


def _applies(policy: Policy, role: str, command: str) -> bool:
    return (policy.command in (command, "ALL")) and (role in policy.roles or "public" in policy.roles)


def _clause_text(policy: Policy, command: str, clause: str) -> str | None:
    if clause == "USING":
        return policy.using
    # PostgreSQL uses USING as the check when an UPDATE or ALL policy has none.
    if policy.check is None and command == "UPDATE":
        return policy.using
    return policy.check


def _combine(world, texts_permissive, texts_restrictive):
    """The effective TRUE condition of a clause: any permissive and every
    restrictive policy true. No permissive policy means nothing is admitted."""
    if not texts_permissive:
        return z3.BoolVal(False)
    permissive = [encode.encode(sqlexpr.parse(t), world)[0] for t in texts_permissive]
    restrictive = [encode.encode(sqlexpr.parse(t), world)[0] for t in texts_restrictive]
    return z3.And(z3.Or(*permissive), *restrictive)


def _check(world, assumed, goal, timeout_ms, rlimit=None):
    solver = z3.Solver()
    solver.set(timeout=timeout_ms)
    if rlimit is not None:  # a deterministic budget, for testing UNKNOWN
        solver.set(rlimit=rlimit)
    solver.add(*assumed)
    solver.add(world.t_tx <= world.t)  # a transaction starts no later than its statements
    solver.add(goal)
    started = time.perf_counter()
    result = solver.check()
    elapsed = (time.perf_counter() - started) * 1000
    reason = solver.reason_unknown() if result == z3.unknown else ""
    model = solver.model() if result == z3.sat else None
    return result, elapsed, reason, model


# Ask for both kinds of mismatch: a policy admitting too much or denying an allowed row.
def verify_clause(conn_columns, table, category, role, command, clause, policies,
                  timeout_ms=DEFAULT_TIMEOUT_MS, rlimit=None, key_column=None) -> ClauseResult:
    """Take column metadata, a table, role, command, clause and policies. Return the proof result and
    any witness; unsupported expressions yield UNKNOWN. It changes no database data. Both directions
    are checked to detect excessive and missing access."""
    prop = EXPECTED.get((role, command, clause), "none")
    applicable = [p for p in policies if _applies(p, role, command)
                  and _clause_text(p, command, clause) is not None]
    names = [p.name for p in applicable]
    world = encode.World(table, conn_columns)
    try:
        policy_true = _combine(
            world,
            [_clause_text(p, command, clause) for p in applicable if p.permissive],
            [_clause_text(p, command, clause) for p in applicable if not p.permissive])
    except (sqlexpr.ParseError, encode.Unsupported) as exc:
        return ClauseResult(table, role, command, clause, prop, names, UNKNOWN,
                            "unknown", "unknown", 0, f"no SMT meaning: {exc}")
    # P is the policy read back from PostgreSQL. A is the separately written intended rule.
    authorised = spec.PROPERTIES[prop](world, category) if prop != "none" else z3.BoolVal(False)
    assumed = assumptions.encode_all(world, category)

    # P and not A asks whether the installed policy grants an unauthorised row.
    over, over_ms, over_reason, over_model = _check(
        world, assumed, z3.And(policy_true, z3.Not(authorised)), timeout_ms, rlimit)
    # A and not P asks whether an authorised row is wrongly denied.
    under, under_ms, under_reason, under_model = _check(
        world, assumed, z3.And(authorised, z3.Not(policy_true)), timeout_ms, rlimit)

    if over == z3.sat:
        outcome = OVER
    elif under == z3.sat:
        outcome = UNDER
    elif over == z3.unsat and under == z3.unsat:
        outcome = FAITHFUL
    else:
        # A timeout or other unknown solver result is not proof of faithfulness.
        outcome = UNKNOWN
    witness = None
    if over == z3.sat or under == z3.sat:
        witness = {}
        texts = [_clause_text(p, command, clause) for p in applicable]
        for side, result, model, spec_admits in (("over", over, over_model, False),
                                                   ("under", under, under_model, True)):
            if result != z3.sat:
                continue
            state = counterexample.decode(model, world, table, category, role)
            state["specification_admits_row"] = spec_admits
            if len(texts) == 1 and key_column and "_history" not in texts[0]:
                state["repro_sql"] = counterexample.repro_sql(state, texts[0], key_column)
            witness[side] = state
    reason = "; ".join(r for r in (over_reason, under_reason) if r)
    return ClauseResult(table, role, command, clause, prop, names, outcome, str(over), str(under),
                        round(over_ms + under_ms), reason, witness)


# Read the installed policies and verify each relevant role, command and clause.
def verify_table(conn, table: str, timeout_ms=DEFAULT_TIMEOUT_MS, rlimit=None) -> TableReport:
    """Take a PostgreSQL connection and table. Read its category, constraints, columns and stored
    policies; return a TableReport. Missing or unenforced assumptions cause refusal rather than an
    unsound proof."""
    category = conn.execute(
        "SELECT category_code FROM consent.table_category WHERE schema_name = 'app' AND table_name = %s",
        (table,)).fetchone()
    if category is None:
        raise assumptions.AssumptionNotEnforced(f"app.{table} has no consent.table_category row")
    assumptions.check_enforced(conn, table)
    policies = load_policies(conn, table)
    columns = load_columns(conn, table)
    key = conn.execute(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a"
        " ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]"
        " WHERE i.indrelid = %s::regclass AND i.indisprimary", (f"app.{table}",)).fetchone()
    report = TableReport(table, category[0], policies={p.name: p for p in policies})
    roles = {"adce_app", "adce_lifecycle", "adce_auditor"} | {r for p in policies for r in p.roles} - {"public"}
    for role in sorted(roles):
        for command, clauses in CLAUSES.items():
            for clause in clauses:
                expected = (role, command, clause) in EXPECTED
                touched = any(_applies(p, role, command) for p in policies)
                if not expected and not touched:
                    continue
                result = verify_clause(columns, table, category[0], role, command, clause,
                                       policies, timeout_ms, rlimit, key[0] if key else None)
                report.clauses.append(result)
                report.solver_ms += result.solver_ms
    return report


def governed_tables(conn) -> list[str]:
    """Read app table names from PostgreSQL metadata and return them in order. This function does not
    write data."""
    rows = conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p') ORDER BY c.relname").fetchall()
    return [r[0] for r in rows]


def verify_all(conn, timeout_ms=DEFAULT_TIMEOUT_MS, rlimit=None) -> list[TableReport]:
    """Take a connection and solver limits; verify every governed table and return reports. It reads
    metadata and policies but does not write database rows."""
    return [verify_table(conn, table, timeout_ms, rlimit) for table in governed_tables(conn)]


def all_faithful(reports: list[TableReport]) -> bool:
    """Take reports and return whether every clause is FAITHFUL. It inspects memory only; UNKNOWN is
    not faithful."""
    return all(c.outcome == FAITHFUL for r in reports for c in r.clauses)


def solver_version() -> str:
    """Return the installed Z3 version string. It does not access either database."""
    return f"z3 {z3.get_version_string()}"


def summary(reports: list[TableReport]) -> dict:
    """Take verification reports and return a summary dictionary. It uses in-memory results and does
    not write database data."""
    return {
        "solver": solver_version(),
        "timeout_ms": DEFAULT_TIMEOUT_MS,
        "tables": [{
            "table": f"app.{r.table}", "category": r.category, "solver_ms": r.solver_ms,
            "clauses": [{
                "role": c.role, "command": c.command, "clause": c.clause, "property": c.prop,
                "policies": c.policies, "outcome": c.outcome, "over": c.over, "under": c.under,
                "solver_ms": c.solver_ms, "reason": c.reason, "counterexample": c.counterexample,
            } for c in r.clauses],
        } for r in reports],
    }


def main(argv: list[str] | None = None) -> int:
    """Run the verifier from command-line arguments, print a report and return an exit code. It reads
    PostgreSQL metadata and policy state; it does not install policies."""
    parser = argparse.ArgumentParser(description="Prove the installed policies faithful.")
    parser.add_argument("--dsn", default=None, help="owner DSN (default: PG_OWNER_DSN)")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    args = parser.parse_args(argv)
    with psycopg.connect(args.dsn or config.owner_dsn()) as conn:
        reports = verify_all(conn)
    if args.json:
        print(json.dumps(summary(reports), indent=2, default=str))
    else:
        for r in reports:
            for c in r.clauses:
                print(f"app.{r.table:17} {c.role:15} {c.command:6} {c.clause:10} {c.prop:8}"
                      f" {c.outcome:16} over={c.over} under={c.under} {c.solver_ms} ms"
                      + (f"  ({c.reason})" if c.reason else ""))
        total = sum(r.solver_ms for r in reports)
        print(f"{solver_version()}; {sum(len(r.clauses) for r in reports)} clauses; {total} ms")
    return 0 if all_faithful(reports) else 1


if __name__ == "__main__":
    sys.exit(main())
