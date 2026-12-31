"""The verifier, live: prove the installed policy, or break it and get a counterexample.

    python demo/panels/live_verifier.py none     prove app.txn's installed policies
    python demo/panels/live_verifier.py M1       install mutation M1 in a rolled-back transaction and prove it

The mutation is one of the verifier's own compiler mutations
(adce.verifier.mutate.COMPILER). It is installed as the table owner inside a
transaction that always rolls back, read back from pg_policy and proved
exactly as a real installation is, so nothing outside that transaction ever
sees it. Prints one JSON object.
"""

import json
import sys

import psycopg

from adce.compiler import install
from adce.db import config
from adce.verifier import mutate
from adce.verifier import verify as verifier

MUTATIONS = {m.id: m for m in mutate.COMPILER}


def _clauses(report):
    return [{"role": c.role, "command": c.command, "clause": c.clause, "outcome": c.outcome,
             "solver_ms": c.solver_ms} for c in report.clauses]


def prove_installed(conn) -> dict:
    report = verifier.verify_table(conn, mutate.TABLE)
    return {"mutation": None, "table": mutate.ROW, "clauses": _clauses(report),
            "faithful": all(c.outcome == verifier.FAITHFUL for c in report.clauses),
            "solver": verifier.solver_version()}


def prove_mutated(conn, m) -> dict:
    specs = install.policy_specs(mutate.TABLE, mutate.CATEGORY)
    original = next(s for s in specs if s.name == m.policy)
    mutated = m.mutate(original)
    clause = "check" if m.clause[2] == "WITH CHECK" else "using"
    with conn.transaction(force_rollback=True):
        for name, in conn.execute("SELECT polname FROM pg_policy WHERE polrelid = %s::regclass",
                                  (mutate.ROW,)).fetchall():
            conn.execute(f'DROP POLICY "{name}" ON {mutate.ROW}')
        for spec in specs:
            conn.execute((mutated if spec.name == m.policy else spec).ddl())
        report = verifier.verify_table(conn, mutate.TABLE)
    target = next(c for c in report.clauses if (c.role, c.command, c.clause) == m.clause)
    witness = target.counterexample or {}
    side = "over" if "over" in witness else "under" if "under" in witness else None
    state = witness.get(side) if side else None
    return {
        "mutation": {"id": m.id, "description": m.description, "policy": m.policy,
                     "clause": " ".join(m.clause), "expected": m.expected},
        "table": mutate.ROW, "observed": target.outcome, "detected": target.outcome == m.expected,
        "solver_ms": target.solver_ms, "solver": verifier.solver_version(),
        "before": getattr(original, clause), "after": getattr(mutated, clause),
        "counterexample": None if state is None else {
            "side": side,
            "meaning": ("the mutated policy admits a row the specification refuses" if side == "over"
                        else "the mutated policy refuses a row the specification admits"),
            "explanation": state.get("explanation"),
            "repro_sql": state.get("repro_sql")},
        "clauses": _clauses(report),
        "rolled_back": True,
    }


def main(arg: str) -> dict:
    with psycopg.connect(config.owner_dsn()) as conn:
        result = prove_installed(conn) if arg == "none" else prove_mutated(conn, MUTATIONS[arg])
        # The mutation was rolled back: what is installed is still faithful.
        result["installed_after"] = prove_installed(conn)["faithful"]
    return result


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "none"
    if name != "none" and name not in MUTATIONS:
        sys.exit(f"none or one of {', '.join(MUTATIONS)}")
    print(json.dumps(main(name), default=str))
