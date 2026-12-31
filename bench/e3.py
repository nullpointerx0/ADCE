"""E3, read-path overhead of the policies (docs/evaluation/EVALUATION.md E3).

Two arms over the same tables and data:

- **baseline**: the bootstrap superuser, to which row-level security does
  not apply, so no policy is evaluated. This is EVALUATION.md's arm 1 in
  substance (no enforcement), without building a second copy of the schema.
- **adce**: ``adce_app`` with the purpose declared, so every row is checked
  by the installed policy.

The arms return different numbers of rows for the same query, because the
policy filters; that is part of what enforcement costs and is reported next
to the latency. Arm 3 (no supporting indexes) is bench/e3_arm3.py; arm 4
(per-artefact policies) is not measured.

Before measuring, ``VACUUM ANALYZE`` runs on the consent and governed tables
(EVALUATION_V2.md rule 7), so the visibility map is current and the policy's
artefact lookup can be an index-only scan; that is a best case, stated as
such. Latency is client-side wall time for execute and fetch, warm, over
``repetitions`` runs after ``warmup`` runs; one ``EXPLAIN (ANALYZE,
BUFFERS)`` per arm and query is stored as the explanation.
"""

import csv
import json
import statistics
import time

import psycopg

from adce.db import config as dbconfig

QUERIES = {
    "point": ("SELECT * FROM app.txn WHERE txn_id = %(txn)s", "one transaction by key"),
    "range": ("SELECT * FROM app.txn WHERE account_id = %(account)s", "one account's transactions"),
    "join": (("SELECT c.customer_id, count(*), sum(t.amount) FROM app.customer c"
             " JOIN app.account a USING (customer_id) JOIN app.txn t USING (account_id)"
             " GROUP BY c.customer_id"), "three governed tables joined and aggregated"),
    "full_count": ("SELECT count(*), sum(amount) FROM app.txn", "every transaction, aggregated"),
}
VACUUMED = ["consent.consent_artefact", "consent.artefact_purpose", "consent.artefact_category",
            "app.customer", "app.account", "app.txn", "app.loan_application"]


def _params(conn, purpose):
    # A key and an account the adce arm can see, so both arms do comparable work.
    with conn.transaction():
        conn.execute(f"SET LOCAL app.purpose = '{purpose}'")
        txn, account = conn.execute("SELECT txn_id, account_id FROM app.txn ORDER BY txn_id LIMIT 1").fetchone()
    return {"txn": txn, "account": account}


def _session(conn, arm, purpose):
    if arm == "adce":
        conn.execute(f"SET LOCAL app.purpose = '{purpose}'")


def _time(conn, arm, purpose, sql, params, n):
    samples, rows = [], None
    for _ in range(n):
        with conn.transaction():
            _session(conn, arm, purpose)
            started = time.perf_counter()
            result = conn.execute(sql, params).fetchall()
            samples.append((time.perf_counter() - started) * 1000)
        rows = len(result)
    return samples, rows


def _plan(conn, arm, purpose, sql, params):
    with conn.transaction():
        _session(conn, arm, purpose)
        return conn.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", params).fetchone()[0]


def _walk(node):
    yield node
    for child in node.get("Plans", []):
        yield from _walk(child)


def index_only_lookups(plan) -> list[dict]:
    """Index-only scans on the lineage index, with their heap fetches and loops."""
    found = []
    for node in _walk(plan[0]["Plan"]):
        if node.get("Node Type") == "Index Only Scan" and \
                node.get("Index Name") == "consent_artefact_one_active_per_lineage":
            found.append({"heap_fetches": node.get("Heap Fetches"), "loops": node.get("Actual Loops")})
    return found


def run(config, out):
    cfg = config["e3"]
    purpose = cfg["purpose"]
    with psycopg.connect(dbconfig.superuser_dsn(), autocommit=True) as su:
        for table in VACUUMED:
            su.execute(f"VACUUM ANALYZE {table}")
    raw, plans = out / "raw", out / "plans"
    raw.mkdir(exist_ok=True)
    plans.mkdir(exist_ok=True)
    results = []
    with psycopg.connect(dbconfig.app_dsn()) as app, psycopg.connect(dbconfig.superuser_dsn()) as su:
        params = _params(app, purpose)
        for name, (sql, description) in QUERIES.items():
            for arm, conn in (("baseline", su), ("adce", app)):
                _time(conn, arm, purpose, sql, params, cfg["warmup"])
                samples, rows = _time(conn, arm, purpose, sql, params, cfg["repetitions"])
                plan = _plan(conn, arm, purpose, sql, params)
                (plans / f"e3_{name}_{arm}.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
                q = statistics.quantiles(samples, n=4)
                results.append({
                    "query": name, "description": description, "arm": arm, "rows_returned": rows,
                    "n": len(samples), "median_ms": statistics.median(samples), "p25_ms": q[0], "p75_ms": q[2],
                    "min_ms": min(samples), "max_ms": max(samples),
                    "server_execution_ms": plan[0]["Execution Time"],
                    "lineage_index_only_scans": index_only_lookups(plan),
                })
                with open(raw / f"e3_{name}_{arm}.csv", "w", newline="", encoding="utf-8") as f:
                    f.write("latency_ms\n" + "\n".join(f"{s:.4f}" for s in samples) + "\n")
    with open(raw / "e3_summary.csv", "w", newline="", encoding="utf-8") as f:
        fields = ["query", "arm", "rows_returned", "n", "median_ms", "p25_ms", "p75_ms", "min_ms", "max_ms",
                  "server_execution_ms"]
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)
    (raw / "e3_results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    return results
