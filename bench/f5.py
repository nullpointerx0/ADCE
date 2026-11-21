"""F5 measurements: what authorisation time travel costs (FEATURES_V2.md F5).

    python -m bench.f5 [--reps 15] [--artefacts 200] [--query-reps 20]

1. **Write amplification and its cost.** Changing an artefact now writes history rows. For ``--artefacts`` artefacts
   (each with 2 purposes and 3 categories) it counts the rows added to the three history tables by inserting them and
   by withdrawing them, and times both against the same operation with the three history triggers disabled, arms
   interleaved, in transactions that roll back. Seconds, median with min and max.
2. **Storage (E4).** Rows and bytes of the three history tables against the three tables they shadow, on the loaded seed.
3. **The common path is unchanged.** ``adce_app``'s read and write policies are rendered from ``semantics`` as
   before; the harness renders them from this commit and from the commit of tag ``v2.0-f2`` (the last before F5) and
   compares the text byte for byte, for every governed table, and compares the plans of the E3 queries as ``adce_app``
   with ``app.as_of`` unset against the same with it set.
4. **The cost of reading the past.** The E3 queries as ``adce_auditor`` at ``app.as_of`` = now against the same as
   ``adce_app``, in one rolled-back transaction each, ratio of medians.

Baseline for 1 and 3 is main before F5 (the ``v1-baseline`` tag cannot run this harness; gate G2, 2026-11-21).
Writes bench/results/<UTC timestamp>-f5/.
"""

import argparse
import importlib.util
import json
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from adce.compiler import install, semantics
from adce.db import config as dbconfig
from bench import meta
from bench.e3 import QUERIES, VACUUMED

ROOT = Path(__file__).resolve().parents[1]
PURPOSE = "LOAN_ASSESSMENT"
TRIGGERS = (("consent.consent_artefact", "consent_artefact_history"), ("consent.artefact_purpose", "artefact_purpose_history"),
            ("consent.artefact_category", "artefact_category_history"))
HISTORY = ("consent_artefact_history", "artefact_purpose_history", "artefact_category_history")
SHADOWED = ("consent_artefact", "artefact_purpose", "artefact_category")


def history_rows(conn) -> int:
    return sum(conn.execute(f"SELECT count(*) FROM consent.{t}").fetchone()[0] for t in HISTORY)


def write_rep(conn, with_history: bool, n: int) -> dict:
    principal = uuid.uuid4()
    with conn.transaction(force_rollback=True):
        if not with_history:
            for table, trigger in TRIGGERS:
                conn.execute(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}")
        conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)", (principal, f"bench-{principal}@testcm"))
        before = history_rows(conn)
        ids = [uuid.uuid4() for _ in range(n)]
        started = time.perf_counter()
        for a in ids:
            conn.execute(
                "INSERT INTO consent.consent_artefact (artefact_id, principal_id, fiduciary_id, cm_id, consent_start, consent_expiry,"
                " data_life_days, status, source_doc_id, content_digest) SELECT %s, %s, (SELECT fiduciary_id FROM consent.data_fiduciary LIMIT 1),"
                " (SELECT cm_id FROM consent.consent_manager LIMIT 1), now() - interval '1 day', now() + interval '365 days', 365,"
                " 'ACTIVE', 'bench:' || %s, repeat('0', 64)", (a, principal, str(a)))
            conn.execute("INSERT INTO consent.artefact_purpose VALUES (%s, 'LOAN_ASSESSMENT'), (%s, 'CROSS_SELL')", (a, a))
            conn.execute("INSERT INTO consent.artefact_category VALUES (%s, 'BANK_TRANSACTIONS'), (%s, 'ACCOUNT_DETAILS'), (%s, 'CONTACT_DETAILS')", (a, a, a))
        insert_s = time.perf_counter() - started
        after_insert = history_rows(conn)
        started = time.perf_counter()
        conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE principal_id = %s", (principal,))
        withdraw_s = time.perf_counter() - started
        after_withdraw = history_rows(conn)
    return {"insert_s": insert_s, "withdraw_s": withdraw_s, "rows_on_insert": after_insert - before,
            "rows_on_withdrawal": after_withdraw - after_insert}


def summary(samples):
    return {"n": len(samples), "median": statistics.median(samples), "min": min(samples), "max": max(samples)}


def storage(conn) -> list[dict]:
    out = []
    for h, base in zip(HISTORY, SHADOWED, strict=True):
        hr, hb = conn.execute(f"SELECT count(*), pg_total_relation_size('consent.{h}') FROM consent.{h}").fetchone()
        br, bb = conn.execute(f"SELECT count(*), pg_total_relation_size('consent.{base}') FROM consent.{base}").fetchone()
        out.append({"history": h, "history_rows": hr, "history_bytes": hb, "table": base, "table_rows": br, "table_bytes": bb})
    return out


def old_semantics():
    """The semantics module as it was at the last commit before F5 (tag v2.0-f2), loaded from git."""
    source = subprocess.run(["git", "show", "v2.0-f2:src/adce/compiler/semantics.py"], capture_output=True, text=True, cwd=ROOT, check=True).stdout
    path = Path(tempfile.mkdtemp()) / "semantics_before_f5.py"
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("semantics_before_f5", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def app_policy_text_unchanged(conn) -> dict:
    old = old_semantics()
    categories = install.table_categories(conn, install.governed_tables(conn))
    same = []
    for table, category in categories.items():
        row = f"app.{table}"
        same.append(all((
            semantics.authorises_read_sql(row, category) == old.authorises_read_sql(row, category),
            semantics.authorises_create_sql(row, category) == old.authorises_create_sql(row, category),
            semantics.erasable_sql(row, category) == old.erasable_sql(row, category))))
    return {"tables_compared": len(same), "identical": all(same)}


def plans_with_and_without_as_of(conn) -> dict:
    out = {}
    with conn.transaction(force_rollback=True):
        conn.execute("SET LOCAL ROLE adce_app")
        conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        conn.execute("SET LOCAL app.max_stale_seconds = '86400'")
        txn, account = conn.execute("SELECT txn_id, account_id FROM app.txn ORDER BY txn_id LIMIT 1").fetchone()
        params = {"txn": txn, "account": account}

        def plan(sql):
            return "\n".join(r[0] for r in conn.execute(f"EXPLAIN (COSTS OFF) {sql}", params))
        without = {name: plan(sql) for name, (sql, _) in QUERIES.items()}
        conn.execute("SET LOCAL app.as_of = '1'")
        with_ = {name: plan(sql) for name, (sql, _) in QUERIES.items()}
    for name in QUERIES:
        out[name] = {"identical": without[name] == with_[name], "mentions_history": "history" in with_[name]}
    return out


def read_cost(conn, n, warmup) -> dict:
    results = {}
    for role in ("adce_app", "adce_auditor"):
        with conn.transaction(force_rollback=True):
            conn.execute(f"SET LOCAL ROLE {role}")
            conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
            if role == "adce_app":
                conn.execute("SET LOCAL app.max_stale_seconds = '86400'")
            else:
                conn.execute(f"SET LOCAL app.as_of = '{int(time.time()) + 0}'")
            txn, account = conn.execute("SELECT txn_id, account_id FROM app.txn ORDER BY txn_id LIMIT 1").fetchone() if role == "adce_app" else (None, None)
            conn.execute("RESET ROLE")
            txn, account = conn.execute("SELECT txn_id, account_id FROM app.txn ORDER BY txn_id LIMIT 1").fetchone()
            conn.execute(f"SET LOCAL ROLE {role}")
            for name, (sql, _) in QUERIES.items():
                params = {"txn": txn, "account": account}
                samples, rows = [], None
                for i in range(warmup + n):
                    started = time.perf_counter()
                    rows = len(conn.execute(sql, params).fetchall())
                    if i >= warmup:
                        samples.append((time.perf_counter() - started) * 1000)
                results.setdefault(name, {})[role] = {"median_ms": statistics.median(samples), "min_ms": min(samples),
                                                      "max_ms": max(samples), "rows": rows}
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reps", type=int, default=15)
    parser.add_argument("--artefacts", type=int, default=200)
    parser.add_argument("--query-reps", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=3)
    args = parser.parse_args(argv)
    out = ROOT / "bench" / "results" / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-f5")
    out.mkdir(parents=True)
    info = meta.collect({"seed": 20261005}, 0.0)
    info.pop("free_disk_gb_at_start", None)
    info.update(run=out.name, dataset=meta.dataset("default"), reps=args.reps, artefacts=args.artefacts, query_reps=args.query_reps)
    results = {}
    with psycopg.connect(dbconfig.superuser_dsn()) as su:
        for table in VACUUMED + [f"consent.{t}" for t in HISTORY]:
            su.autocommit = True
            su.execute(f"VACUUM ANALYZE {table}")
        su.autocommit = False
        reps = {True: [], False: []}
        for i in range(args.reps):
            for arm in ((True, False) if i % 2 == 0 else (False, True)):
                reps[arm].append(write_rep(su, arm, args.artefacts))
        results["write"] = {
            ("with history" if arm else "without history"): {
                "insert_s": summary([r["insert_s"] for r in rs]), "withdraw_s": summary([r["withdraw_s"] for r in rs]),
                "history_rows_on_insert": rs[0]["rows_on_insert"], "history_rows_on_withdrawal": rs[0]["rows_on_withdrawal"]}
            for arm, rs in reps.items()}
        results["storage"] = storage(su)
        results["policy_text"] = app_policy_text_unchanged(su)
        results["plans"] = plans_with_and_without_as_of(su)
        results["read_cost"] = read_cost(su, args.query_reps, args.warmup)
        su.rollback()
    w = results["write"]
    lines = [f"# F5 measurements, {out.name}", "",
             (f"Commit `{info['git_commit'][:12]}`" + (" (working tree had uncommitted changes)" if info["git_dirty"] else "")
              + f"; default seed ({info['dataset']['txn_rows']} transactions), seed {info['seed']}; PostgreSQL {info['postgresql']}."
              f" {args.reps} interleaved repetitions of {args.artefacts} artefacts each with 2 purposes and 3 categories, in transactions that roll back;"
              f" {args.query_reps} repetitions per read query. Baseline: main before F5 (gate G2, 2026-11-21). Preliminary: one machine,"
              " one run of each cell, medians with min and max. Generated by `python -m bench.f5`."), "",
             "## Write amplification and its cost", "",
             (f"Per artefact of this shape: {w['with history']['history_rows_on_insert'] / args.artefacts:.0f} history rows written when it is"
              f" ingested (1 artefact, 2 purposes, 3 categories), {w['with history']['history_rows_on_withdrawal'] / args.artefacts:.0f} when it is withdrawn"
              " (the open version closed, a new one opened)."), "",
             "| Operation on all artefacts | without history, s | with history, s | with over without |", "|---|---|---|---|"]
    for key, label in (("insert_s", "insert (artefact, purposes, categories)"), ("withdraw_s", "withdraw (status UPDATE)")):
        a, b = w["without history"][key], w["with history"][key]
        lines.append(f"| {label} | {a['median']:.4f} ({a['min']:.4f}, {a['max']:.4f}) | {b['median']:.4f} ({b['min']:.4f}, {b['max']:.4f}) | {b['median'] / a['median']:.2f}x |")
    lines += ["", "## Storage on the loaded seed (E4)", "", "| History table | rows | bytes | shadowed table | rows | bytes |", "|---|---|---|---|---|---|"]
    for s in results["storage"]:
        lines.append(f"| {s['history']} | {s['history_rows']} | {s['history_bytes']} | {s['table']} | {s['table_rows']} | {s['table_bytes']} |")
    pt = results["policy_text"]
    lines += ["", "## The common path", "",
              f"`adce_app`'s read, create and erasable policy text, rendered at this commit and at tag `v2.0-f2`, for {pt['tables_compared']} governed tables: "
              f"{'byte-identical' if pt['identical'] else 'DIFFERENT'}. The E3 query plans as `adce_app` with `app.as_of` unset and set to 1: "
              + ", ".join(f"{k} {'identical' if v['identical'] else 'DIFFERENT'}" for k, v in results["plans"].items()) + ".", "",
              "## Reading the past: the E3 queries as `adce_auditor` at `app.as_of` = now, against `adce_app`", "",
              "| Query | adce_app ms | adce_auditor ms (min, max) | auditor over app | rows app / auditor |", "|---|---|---|---|---|"]
    for name, r in results["read_cost"].items():
        a, b = r["adce_app"], r["adce_auditor"]
        lines.append(f"| {name} | {a['median_ms']:.2f} | {b['median_ms']:.2f} ({b['min_ms']:.2f}, {b['max_ms']:.2f}) | {b['median_ms'] / a['median_ms']:.2f}x | {a['rows']} / {b['rows']} |")
    lines.append("")
    (out / "meta.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (out / "results.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
