"""E3 arm 3: the policy without its supporting indexes (EVALUATION.md E3).

    python -m bench.e3_arm3 [--repetitions 20]

Arm 3 needs the indexes gone, so it runs as the bootstrap superuser inside
one transaction that always rolls back: every index on the three consent
tables the policy reads is dropped (constraints with CASCADE), except
consent_artefact's primary key, which the foreign keys need and which is not
on the policy's lineage path; then ``SET LOCAL ROLE adce_app`` and the
purpose are set and E3's queries are timed. Nothing is committed.

For a like-for-like comparison, arm 2 is timed the same way in its own
rolled-back transaction with the indexes present. Client-side milliseconds,
warm, after warm-up runs, with one EXPLAIN (ANALYZE, BUFFERS) per arm and
query stored. Meant for the default seed: without the indexes each row read
scans the consent tables. Writes bench/results/<UTC timestamp>-e3arm3/.
"""

import argparse
import json
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from adce.db import config as dbconfig
from bench import meta
from bench.e3 import QUERIES

ROOT = Path(__file__).resolve().parents[1]
TABLES = ("consent_artefact", "artefact_purpose", "artefact_category")
KEEP = {"consent_artefact_pkey"}
PURPOSE = "LOAN_ASSESSMENT"


def drop_supporting_indexes(conn) -> list[str]:
    dropped = []
    rows = conn.execute("""
        SELECT i.relname, t.relname, c.conname
        FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_class t ON t.oid = x.indrelid
        LEFT JOIN pg_constraint c ON c.conindid = x.indexrelid AND c.conrelid = x.indrelid
        WHERE t.relnamespace = 'consent'::regnamespace AND t.relname = ANY(%s)
        ORDER BY 2, 1""", (list(TABLES),)).fetchall()
    for index, table, constraint in rows:
        if index in KEEP:
            continue
        if constraint:
            conn.execute(f'ALTER TABLE consent.{table} DROP CONSTRAINT "{constraint}" CASCADE')
        else:
            conn.execute(f'DROP INDEX consent."{index}"')
        dropped.append(index)
    return dropped


def measure(conn, arm, n, warmup, params, plans_dir) -> list[dict]:
    results = []
    for name, (sql, description) in QUERIES.items():
        samples, rows = [], None
        for i in range(warmup + n):
            t0 = time.perf_counter()
            result = conn.execute(sql, params).fetchall()
            ms = (time.perf_counter() - t0) * 1000
            if i >= warmup:
                samples.append(ms)
            rows = len(result)
        if name == "point" and rows != 1:
            raise RuntimeError(f"the point query returned {rows} rows: the arm timed the zero-row path")
        plan = conn.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", params).fetchone()[0]
        (plans_dir / f"e3_{name}_{arm}.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
        results.append({"query": name, "description": description, "arm": arm, "rows_returned": rows,
                        "n": len(samples), "median_ms": statistics.median(samples),
                        "min_ms": min(samples), "max_ms": max(samples),
                        "server_execution_ms": plan[0]["Execution Time"]})
    return results


def run_arm(arm, n, warmup, plans_dir):
    with psycopg.connect(dbconfig.superuser_dsn()) as conn, conn.transaction(force_rollback=True):
        dropped = drop_supporting_indexes(conn) if arm == "arm3" else []
        conn.execute("SET LOCAL ROLE adce_app")
        conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        # One long transaction per arm: F1's staleness bound (5 s by default) must not end it, or the
        # arm would time the zero-row path. The point query below is the guard.
        conn.execute("SET LOCAL app.max_stale_seconds = '86400'")
        txn, account = conn.execute("SELECT txn_id, account_id FROM app.txn ORDER BY txn_id LIMIT 1").fetchone()
        return measure(conn, arm, n, warmup, {"txn": txn, "account": account}, plans_dir), dropped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repetitions", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=3)
    args = parser.parse_args(argv)
    out = ROOT / "bench" / "results" / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-e3arm3")
    plans = out / "plans"
    plans.mkdir(parents=True)
    info = meta.collect({"seed": 20261005}, 0.0)
    info.pop("free_disk_gb_at_start", None)
    info.update(run=out.name, dataset=meta.dataset("default"), repetitions=args.repetitions, warmup=args.warmup)
    arm2, _ = run_arm("arm2", args.repetitions, args.warmup, plans)
    arm3, dropped = run_arm("arm3", args.repetitions, args.warmup, plans)
    by = {(r["query"], r["arm"]): r for r in arm2 + arm3}
    lines = [f"# E3 arm 3: without the policy-supporting indexes, {out.name}", "",
             (f"Commit `{info['git_commit'][:12]}`" + (" (working tree had uncommitted changes)" if info["git_dirty"] else "")
              + f"; dataset {info['dataset']['name']}: {info['dataset']['txn_rows']} txn rows; PostgreSQL"
              f" {info['postgresql']}. Both arms as `adce_app` under {PURPOSE}, each inside a transaction that"
              f" rolls back; N = {args.repetitions} after {args.warmup} warm-up runs; client-side ms. Arm 3 dropped:"
              f" {', '.join(dropped)}. Generated by `python -m bench.e3_arm3`. Preliminary: one machine, one client."),
             "", "| Query | rows | arm 2 median ms | arm 3 median ms | arm 3 min | arm 3 max | arm 3 over arm 2 |",
             "|---|---|---|---|---|---|---|"]
    for name in QUERIES:
        a, b = by[(name, "arm2")], by[(name, "arm3")]
        lines.append(f"| {name} | {b['rows_returned']} | {a['median_ms']:.3f} | {b['median_ms']:.3f} |"
                     f" {b['min_ms']:.3f} | {b['max_ms']:.3f} | {b['median_ms'] / a['median_ms']:.2f}x |")
    lines.append("")
    (out / "meta.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (out / "results.json").write_text(json.dumps({"dropped": dropped, "results": arm2 + arm3}, indent=1),
                                      encoding="utf-8")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
