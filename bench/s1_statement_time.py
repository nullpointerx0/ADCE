"""S1: does a clock fixed once per statement let the planner stop looking up consent row by row?

    python -m bench.s1_statement_time [--repetitions 20] [--dataset default|large] [--warmup 3]

The read predicate evaluates every time-dependent condition at ``clock_timestamp()``,
which is volatile, so every row read pays one consent lookup (DECISIONS.md D7, and the
Scaling limitation: 13.70x on the default seed, 43.36x on the large seed). This replaces
it with ``statement_timestamp()``, which is stable within a statement, in every installed
policy, and compares the two:

- **EXPLAIN (ANALYZE, BUFFERS)** of each E3 query under each clock: does the plan stop
  using a per-row SubPlan, or become a semi-join or a hash join?
- **Latency** of each query as ``adce_app`` under the purpose, against the unenforced
  query (the bootstrap superuser), in the same transaction, so the ratio is like for like.
- **The verifier** run on the changed policies: is the changed predicate still FAITHFUL
  to the specification?

Nothing is installed. Each arm runs in one transaction that always rolls back, as the
bootstrap superuser: in the "statement" arm the installed policies are altered inside that
transaction (``ALTER POLICY``), the verifier reads them there, and ``SET LOCAL ROLE
adce_app`` runs the queries. The installed policies, and decision D7, are untouched.

Client-side milliseconds, warm, after warm-up runs, median with min and max (no
percentiles at this N). Writes bench/results/<UTC timestamp>-s1/.
"""

import argparse
import json
import re
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from adce.db import config as dbconfig
from adce.verifier import verify
from bench import meta
from bench.e3 import QUERIES, VACUUMED

ROOT = Path(__file__).resolve().parents[1]
PURPOSE = "LOAN_ASSESSMENT"
CLOCK, STATEMENT = "clock_timestamp()", "statement_timestamp()"


def policies_with_clock(conn) -> list[tuple]:
    return conn.execute(
        "SELECT schemaname, tablename, policyname, qual, with_check FROM pg_policies"
        " WHERE qual LIKE %s OR with_check LIKE %s ORDER BY 1, 2, 3",
        (f"%{CLOCK}%", f"%{CLOCK}%")).fetchall()


def use_statement_clock(conn) -> list[str]:
    """Alter every installed policy that reads clock_timestamp() to read statement_timestamp()."""
    altered = []
    for schema, table, name, qual, check in policies_with_clock(conn):
        clauses = []
        if qual is not None:
            clauses.append(f"USING ({qual.replace(CLOCK, STATEMENT)})")
        if check is not None:
            clauses.append(f"WITH CHECK ({check.replace(CLOCK, STATEMENT)})")
        conn.execute(f'ALTER POLICY "{name}" ON {schema}.{table} {" ".join(clauses)}')
        altered.append(f"{schema}.{table}.{name}")
    return altered


def _walk(node):
    yield node
    for child in node.get("Plans", []):
        yield from _walk(child)


def plan_shape(plan) -> dict:
    """What the plan does about the consent lookup: node counts, and where the time went."""
    nodes = list(_walk(plan[0]["Plan"]))
    counts: dict = {}
    for n in nodes:
        label = n["Node Type"] + (" (SubPlan)" if n.get("Parent Relationship") == "SubPlan" else "")
        counts[label] = counts.get(label, 0) + 1
    lookups = [n for n in nodes if n.get("Node Type") in ("Index Only Scan", "Index Scan")
               and n.get("Relation Name") in ("consent_artefact", "artefact_purpose", "artefact_category")]
    return {"node_counts": counts,
            "subplans": sum(1 for n in nodes if n.get("Parent Relationship") == "SubPlan"),
            "semi_or_hash_joins": sum(1 for n in nodes if "Semi" in n.get("Join Type", "")
                                      or n["Node Type"] in ("Hash Join", "Hash Semi Join", "Hash")),
            "consent_lookup_loops": sum(n.get("Actual Loops", 0) for n in lookups),
            "server_execution_ms": plan[0]["Execution Time"]}


def _time(conn, sql, params, n, warmup):
    samples, rows = [], None
    for i in range(warmup + n):
        started = time.perf_counter()
        result = conn.execute(sql, params).fetchall()
        elapsed = (time.perf_counter() - started) * 1000
        if i >= warmup:
            samples.append(elapsed)
        rows = len(result)
    return samples, rows


def run_arm(arm, n, warmup, plans_dir) -> dict:
    with psycopg.connect(dbconfig.superuser_dsn()) as conn, conn.transaction(force_rollback=True):
        altered = use_statement_clock(conn) if arm == "statement" else []
        installed = conn.execute(
            "SELECT count(*) FROM pg_policies WHERE qual LIKE %s OR with_check LIKE %s",
            (f"%{STATEMENT}%", f"%{STATEMENT}%")).fetchone()[0]
        reports = verify.verify_all(conn)
        verifier = verify.summary(reports)
        verdicts: dict = {}
        for table in verifier["tables"]:
            for clause in table["clauses"]:
                verdicts[clause["outcome"]] = verdicts.get(clause["outcome"], 0) + 1
        conn.execute("SET LOCAL ROLE adce_app")
        conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        conn.execute("SET LOCAL app.max_stale_seconds = '86400'")  # F1: one long transaction per arm
        txn, account = conn.execute("SELECT txn_id, account_id FROM app.txn ORDER BY txn_id LIMIT 1").fetchone()
        params = {"txn": txn, "account": account}
        queries = []
        for name, (sql, description) in QUERIES.items():
            conn.execute("RESET ROLE")
            base, base_rows = _time(conn, sql, params, n, warmup)
            conn.execute("SET LOCAL ROLE adce_app")
            adce, adce_rows = _time(conn, sql, params, n, warmup)
            if name == "point" and adce_rows != 1:
                raise RuntimeError(f"the point query returned {adce_rows} rows: the arm timed the zero-row path")
            plan = conn.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", params).fetchone()[0]
            (plans_dir / f"s1_{arm}_{name}.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
            queries.append({
                "query": name, "description": description, "rows_unenforced": base_rows, "rows_enforced": adce_rows,
                "n": len(adce),
                "unenforced_median_ms": statistics.median(base), "unenforced_min_ms": min(base),
                "unenforced_max_ms": max(base),
                "enforced_median_ms": statistics.median(adce), "enforced_min_ms": min(adce), "enforced_max_ms": max(adce),
                "ratio": statistics.median(adce) / statistics.median(base),
                "plan": plan_shape(plan),
            })
    return {"arm": arm, "policies_altered": altered, "policies_reading_statement_timestamp": installed,
            "verifier_outcomes": verdicts, "verifier": verifier, "queries": queries}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repetitions", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--dataset", default="default", help="label for the data loaded: default or large")
    args = parser.parse_args(argv)
    out = ROOT / "bench" / "results" / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-s1")
    plans = out / "plans"
    plans.mkdir(parents=True)
    with psycopg.connect(dbconfig.superuser_dsn(), autocommit=True) as su:
        for table in VACUUMED:
            su.execute(f"VACUUM ANALYZE {table}")
    info = meta.collect({"seed": 20261005}, 0.0)
    info.pop("free_disk_gb_at_start", None)
    info.update(run=out.name, dataset=meta.dataset(args.dataset), repetitions=args.repetitions, warmup=args.warmup)
    arms = {a: run_arm(a, args.repetitions, args.warmup, plans) for a in ("clock", "statement")}
    d = info["dataset"]
    lines = [f"# S1: statement_timestamp() in the read predicate, {out.name}", "",
             (f"Commit `{info['git_commit'][:12]}`" + (" (working tree had uncommitted changes)" if info["git_dirty"] else "")
              + f"; dataset {d['name']}: {d['txn_rows']} transactions, {d['principals']} principals; seed {info['seed']}"
              + (f" and large seed {d['large_seed']}" if d["large_seed"] else "")
              + f"; PostgreSQL {info['postgresql']}. Each arm in one transaction that rolls back; `adce_app` under"
              f" {PURPOSE}; N = {args.repetitions} after {args.warmup} warm-up runs; client-side ms, median with min and max."
              " Nothing is installed: the statement arm alters the policies inside its rolled-back transaction."
              " Generated by `python -m bench.s1_statement_time`. Preliminary: one machine, one client, one run per arm."),
             "", "## Latency and plan", "",
             ("| Query | clock: ratio | clock: enforced ms (min, max) | clock: SubPlans, consent lookups | "
              "statement: ratio | statement: enforced ms (min, max) | statement: SubPlans, consent lookups, semi/hash joins |"),
             "|---|---|---|---|---|---|---|"]
    by = {(a, q["query"]): q for a, arm in arms.items() for q in arm["queries"]}
    for name in QUERIES:
        c, s = by[("clock", name)], by[("statement", name)]
        lines.append(
            f"| {name} | {c['ratio']:.2f}x | {c['enforced_median_ms']:.2f} ({c['enforced_min_ms']:.2f}, {c['enforced_max_ms']:.2f})"
            f" | {c['plan']['subplans']}, {c['plan']['consent_lookup_loops']}"
            f" | {s['ratio']:.2f}x | {s['enforced_median_ms']:.2f} ({s['enforced_min_ms']:.2f}, {s['enforced_max_ms']:.2f})"
            f" | {s['plan']['subplans']}, {s['plan']['consent_lookup_loops']}, {s['plan']['semi_or_hash_joins']} |")
    lines += ["", "## The verifier on each arm's policies", "",
              "| Arm | Policies reading statement_timestamp() | Clause outcomes |", "|---|---|---|"]
    for a, arm in arms.items():
        lines.append(f"| {a} | {arm['policies_reading_statement_timestamp']} | {json.dumps(arm['verifier_outcomes'])} |")
    bad = [(t["table"], c["role"], c["command"], c["clause"], c["outcome"], c["reason"])
           for t in arms["statement"]["verifier"]["tables"] for c in t["clauses"] if c["outcome"] != "FAITHFUL"]
    if bad:
        lines += ["", "Not FAITHFUL in the statement arm (first five):", ""]
        lines += [f"- {re.sub(r'[|]', '/', ' '.join(map(str, b)))}" for b in bad[:5]]
    lines.append("")
    (out / "meta.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (out / "results.json").write_text(json.dumps(arms, indent=1, default=str), encoding="utf-8")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
