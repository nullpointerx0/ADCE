"""F1 measurements: what bounded staleness costs and buys (FEATURES_V2.md F1, EVALUATION_V2.md).

    python -m bench.f1 [--runs 10] [--overhead-reps 20] [--dataset default|large] [--only exposure,fence,overhead]

Baseline arm: the same predicate without the staleness conjunct, i.e. what v1.0-final enforces. The
``v1-baseline`` tag (2026-11-02) predates signed ingestion, this harness and the large seed, so it cannot
produce this seed or run these measurements; the baseline arm here is the current main's predicate with
the F1 conjunct removed, in the same harness on the same seed (gate G2, 2026-11-21). Its behaviour on the
stale reader is the D2 behaviour of v1-baseline. Nothing is installed by this harness: the baseline arm
alters the policies inside a transaction that always rolls back.

1. **exposure**: a REPEATABLE READ reader as ``adce_app`` takes its snapshot of a lineage's rows, the
   lineage is withdrawn and committed from another connection, and the reader keeps re-reading for
   ``hold`` seconds. Reported per arm: the longest time after the withdrawal's commit at which a read
   still returned rows (median with min and max over N runs). Baseline: unbounded, so as long as the
   hold. F1 arms: bounded by the declared ``app.max_stale_seconds`` (mechanism 1 only).
2. **fence**: N withdrawals with a mix of idle REPEATABLE READ sessions open at the time: some that read
   the withdrawn lineage, some that read another lineage, some that only took a snapshot, and sessions
   opened after the withdrawal. The worker (``terminate``) runs once per withdrawal. Reported: sessions
   fenced per withdrawal, and the share of those that had read the withdrawn lineage, from the harness's
   own client logs (consent.processing_log is not written by anything). A second variant holds an older
   transaction with an xid open, which holds every later snapshot's xmin back: fresh sessions then match
   the fence, and are counted as false positives.
3. **overhead**: the E3 queries as ``adce_app`` with and without the conjunct, in one transaction per
   arm that rolls back (the S1 method), ratio against the unenforced query.

Client-side milliseconds and seconds, median with min and max (no percentiles at this N). Writes
bench/results/<UTC timestamp>-f1/.
"""

import argparse
import json
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from adce.compiler import install, semantics
from adce.db import config as dbconfig
from adce.lifecycle import fence_worker
from bench import meta
from bench.e3 import QUERIES, VACUUMED
from bench.s1_statement_time import plan_shape
from tests.helpers import drop_principal, make_lineage  # the lineage fixtures the tests use

ROOT = Path(__file__).resolve().parents[1]
PURPOSE = "LOAN_ASSESSMENT"
STALE = f"({semantics.conjunct_sql(semantics.Condition.WITHIN_STALE_BOUND, 'app.txn', 'BANK_TRANSACTIONS')}) AND "
COUNT = "SELECT count(*) FROM app.txn WHERE lineage_id = %s"


def use_baseline_policies(conn) -> None:
    """Alter every adce_app policy to the text without the F1 conjunct (inside the caller's transaction)."""
    from psycopg import sql

    categories = install.table_categories(conn, install.governed_tables(conn))
    for table, category in categories.items():
        prefix = f"({semantics.conjunct_sql(semantics.Condition.WITHIN_STALE_BOUND, f'app.{table}', category)}) AND "
        for spec in install.policy_specs(table, category):
            if spec.role != "adce_app":
                continue
            parts = []
            if spec.using is not None:
                parts.append(sql.SQL("USING ({})").format(sql.SQL(spec.using.replace(prefix, "", 1))))
            if spec.check is not None:
                parts.append(sql.SQL("WITH CHECK ({})").format(sql.SQL(spec.check.replace(prefix, "", 1))))
            conn.execute(sql.SQL("ALTER POLICY {} ON {} {}").format(
                sql.Identifier(spec.name), sql.Identifier("app", table), sql.SQL(" ").join(parts)))


def _summary(samples):
    return {"n": len(samples), "median": statistics.median(samples), "min": min(samples), "max": max(samples)}


class Cleanup:
    """What the harness adds to the audit log and the fence table is removed afterwards."""

    def __init__(self):
        with psycopg.connect(dbconfig.superuser_dsn()) as su:
            self.head = su.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
            self.last_event = su.execute("SELECT coalesce(max(event_id), 0) FROM consent.consent_event").fetchone()[0]

    def restore(self, principals):
        with psycopg.connect(dbconfig.superuser_dsn()) as su, su.transaction():
            su.execute("DELETE FROM consent.consent_event WHERE event_id > %s", (self.last_event,))
            su.execute("UPDATE consent.audit_chain_head SET hash = %s, event_id = %s", self.head)
            for principal in principals:
                drop_principal(su, principal)


# ------------------------------------------------------------------ 1. exposure

def _exposure_run(arm, bound, hold, poll, principals):
    with psycopg.connect(dbconfig.superuser_dsn()) as writer:
        lineage = make_lineage(writer, [PURPOSE])
        writer.commit()
    principals.append(lineage["principal_id"])
    reader = psycopg.connect(dbconfig.superuser_dsn(), autocommit=True)
    try:
        reader.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        if arm == "baseline":
            use_baseline_policies(reader)
        reader.execute("SET LOCAL ROLE adce_app")
        reader.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        if bound is not None:
            reader.execute(f"SET LOCAL app.max_stale_seconds = '{bound}'")
        before = reader.execute(COUNT, (lineage["lineage_id"],)).fetchone()[0]
        with psycopg.connect(dbconfig.superuser_dsn()) as other:
            other.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s",
                          (lineage["artefact_id"],))
            other.commit()
        committed = time.perf_counter()
        last_seen, reads_with_rows, reads = 0.0, 0, 0
        while time.perf_counter() - committed < hold:
            n = reader.execute(COUNT, (lineage["lineage_id"],)).fetchone()[0]
            reads += 1
            if n:
                last_seen = time.perf_counter() - committed
                reads_with_rows += 1
            time.sleep(poll)
        reader.execute("ROLLBACK")
    finally:
        reader.close()
    return {"rows_before_withdrawal": before, "last_read_with_rows_s": last_seen, "reads": reads,
            "reads_with_rows": reads_with_rows}


def exposure(runs, hold, poll, principals) -> dict:
    arms = [("baseline", None), ("bounded 1 s", 1), ("bounded 2 s", 2)]
    out = {"hold_s": hold, "poll_s": poll, "arms": {}}
    for label, bound in arms:
        results = [_exposure_run("baseline" if label == "baseline" else "f1", bound, hold, poll, principals)
                   for _ in range(runs)]
        assert all(r["rows_before_withdrawal"] == 3 for r in results), "the reader did not see the lineage first"
        out["arms"][label] = {"bound_s": bound, "runs": results,
                              "last_read_with_rows_s": _summary([r["last_read_with_rows_s"] for r in results])}
    return out


# ------------------------------------------------------------------ 2. fence

def _open(kind, lineage_touched, lineage_other, opened):
    conn = psycopg.connect(dbconfig.app_dsn(), autocommit=True)
    opened.append(conn)
    conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
    conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
    if kind == "touched":
        conn.execute(COUNT, (lineage_touched,)).fetchone()
    elif kind == "other":
        conn.execute(COUNT, (lineage_other,)).fetchone()
    else:  # snapshot only: a statement that reads no governed row
        conn.execute("SELECT 1").fetchone()
    return conn


def fence_run(older_writer: bool, principals) -> dict:
    with psycopg.connect(dbconfig.superuser_dsn()) as su:
        touched = make_lineage(su, [PURPOSE])
        other = make_lineage(su, [PURPOSE])
        su.commit()
    principals += [touched["principal_id"], other["principal_id"]]
    opened, kinds = [], {}
    holder = None
    try:
        if older_writer:
            holder = psycopg.connect(dbconfig.superuser_dsn(), autocommit=True)
            holder.execute("BEGIN")
            holder.execute("SELECT pg_current_xact_id()")      # an xid, held open: it holds xmin back
        for kind in ("touched", "touched", "other", "snapshot"):
            kinds[id(_open(kind, touched["lineage_id"], other["lineage_id"], opened))] = kind
        with psycopg.connect(dbconfig.superuser_dsn()) as su:
            su.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s",
                       (touched["artefact_id"],))
            su.commit()
            fence_id = su.execute("SELECT fence_id FROM consent.withdrawal_fence WHERE artefact_id = %s",
                                  (touched["artefact_id"],)).fetchone()[0]
        for _ in range(3):                                     # sessions that began after the withdrawal
            kinds[id(_open("snapshot", touched["lineage_id"], other["lineage_id"], opened))] = "fresh"
        result = fence_worker.run_once(action="terminate", only=[fence_id])
        alive = {}
        for conn in opened:
            try:
                conn.execute("SELECT 1")
                alive[kinds[id(conn)]] = alive.get(kinds[id(conn)], 0) + 1
            except psycopg.Error:
                pass
    finally:
        for conn in opened + ([holder] if holder else []):
            try:
                conn.close()
            except psycopg.Error:
                pass
    total = {"touched": 2, "other": 1, "snapshot": 1, "fresh": 3}
    terminated = {k: total[k] - alive.get(k, 0) for k in total}
    return {"fenced": result["sessions_actioned"], "seen": result["sessions_seen"], "terminated_by_kind": terminated}


def fence(runs, principals) -> dict:
    out = {}
    for label, older in (("no older open writer", False), ("an older open writer holds xmin back", True)):
        results = [fence_run(older, principals) for _ in range(runs)]
        fenced = sum(r["fenced"] for r in results)
        kinds = {k: sum(r["terminated_by_kind"][k] for r in results) for k in ("touched", "other", "snapshot", "fresh")}
        out[label] = {"runs": results, "fenced_per_withdrawal": _summary([r["fenced"] for r in results]),
                      "terminated_by_kind_total": kinds, "touched_the_lineage": kinds["touched"],
                      "share_that_touched_the_lineage": (kinds["touched"] / fenced) if fenced else None,
                      "fresh_sessions_terminated": kinds["fresh"]}
    return out


# ------------------------------------------------------------------ 3. overhead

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


def overhead_arm(arm, n, warmup, plans_dir) -> list[dict]:
    with psycopg.connect(dbconfig.superuser_dsn()) as conn, conn.transaction(force_rollback=True):
        if arm == "baseline":
            use_baseline_policies(conn)
        conn.execute("SET LOCAL ROLE adce_app")
        conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        # One long transaction per arm: the bound must not end it, or the arm would time the zero-row path.
        conn.execute("SET LOCAL app.max_stale_seconds = '86400'")
        txn, account = conn.execute("SELECT txn_id, account_id FROM app.txn ORDER BY txn_id LIMIT 1").fetchone()
        params = {"txn": txn, "account": account}
        results = []
        for name, (sql, description) in QUERIES.items():
            conn.execute("RESET ROLE")
            base, base_rows = _time(conn, sql, params, n, warmup)
            conn.execute("SET LOCAL ROLE adce_app")
            adce, adce_rows = _time(conn, sql, params, n, warmup)
            if name == "point" and adce_rows != 1:
                raise RuntimeError(f"the point query returned {adce_rows} rows: the arm timed the zero-row path")
            plan = conn.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", params).fetchone()[0]
            (plans_dir / f"f1_{arm}_{name}.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
            results.append({"query": name, "description": description, "rows_unenforced": base_rows,
                            "rows_enforced": adce_rows, "n": len(adce),
                            "unenforced_median_ms": statistics.median(base),
                            "enforced_median_ms": statistics.median(adce), "enforced_min_ms": min(adce),
                            "enforced_max_ms": max(adce), "ratio": statistics.median(adce) / statistics.median(base),
                            "plan": plan_shape(plan)})
        return results


def overhead(n, warmup, plans_dir, first="baseline") -> dict:
    """Both arms, ``first`` going first: the arms run one after the other, so an order effect (the second
    arm finding the cache warmer) is possible and is checked by running the harness in both orders."""
    with psycopg.connect(dbconfig.superuser_dsn(), autocommit=True) as su:
        for table in VACUUMED:
            su.execute(f"VACUUM ANALYZE {table}")
    order = ("baseline", "f1") if first == "baseline" else ("f1", "baseline")
    return {arm: overhead_arm(arm, n, warmup, plans_dir) for arm in order}


# ------------------------------------------------------------------ report

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--hold", type=float, default=3.5)
    parser.add_argument("--poll", type=float, default=0.05)
    parser.add_argument("--overhead-reps", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--dataset", default="default")
    parser.add_argument("--only", default="exposure,fence,overhead")
    parser.add_argument("--first", choices=("baseline", "f1"), default="baseline",
                        help="which arm the overhead measurement runs first")
    args = parser.parse_args(argv)
    parts = set(args.only.split(","))
    out = ROOT / "bench" / "results" / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-f1")
    plans = out / "plans"
    plans.mkdir(parents=True)
    info = meta.collect({"seed": 20261005}, 0.0)
    info.pop("free_disk_gb_at_start", None)
    info.update(run=out.name, dataset=meta.dataset(args.dataset), runs=args.runs, hold_s=args.hold,
                overhead_repetitions=args.overhead_reps, warmup=args.warmup, arm_order_first=args.first, baseline_tag="v1-baseline (see the module docstring)")
    cleanup, principals, results = Cleanup(), [], {}
    try:
        if "exposure" in parts:
            results["exposure"] = exposure(args.runs, args.hold, args.poll, principals)
        if "fence" in parts:
            results["fence"] = fence(args.runs, principals)
    finally:
        cleanup.restore(principals)
    if "overhead" in parts:
        results["overhead"] = overhead(args.overhead_reps, args.warmup, plans, args.first)
    d = info["dataset"]
    lines = [f"# F1 measurements, {out.name}", "",
             (f"Commit `{info['git_commit'][:12]}`" + (" (working tree had uncommitted changes)" if info["git_dirty"] else "")
              + f"; dataset {d['name']}: {d['txn_rows']} transactions, {d['principals']} principals; seed {info['seed']}"
              + (f" and large seed {d['large_seed']}" if d["large_seed"] else "")
              + f"; PostgreSQL {info['postgresql']}. N = {args.runs} per exposure and fence cell, {args.overhead_reps}"
              f" repetitions per overhead query after {args.warmup} warm-up runs. Baseline: the predicate without the F1"
              " conjunct, in the same harness (gate G2, 2026-11-21). Median with min and max. Preliminary: one machine,"
              " one run of each cell. Generated by `python -m bench.f1`."), ""]
    if "exposure" in results:
        e = results["exposure"]
        lines += ["## Exposure after a withdrawal (mechanism 1 only)", "",
                  f"A REPEATABLE READ reader re-reads for {e['hold_s']} s after the withdrawal commits, polling every {e['poll_s']} s.", "",
                  "| Arm | declared bound | longest time after the commit a read still returned rows, s (min, max) | N |",
                  "|---|---|---|---|"]
        for label, a in e["arms"].items():
            s = a["last_read_with_rows_s"]
            lines.append(f"| {label} | {a['bound_s'] if a['bound_s'] is not None else 'none (baseline predicate)'} |"
                         f" {s['median']:.3f} ({s['min']:.3f}, {s['max']:.3f}) | {s['n']} |")
        lines.append("")
    if "fence" in results:
        lines += ["## The fence worker (terminate): sessions fenced per withdrawal", "",
                  ("Per withdrawal the harness leaves open: 2 sessions that read the withdrawn lineage, 1 that read another"
                   " lineage, 1 that only took a snapshot, and opens 3 more after the withdrawal."), "",
                  "| Variant | fenced per withdrawal (min, max) | of all fenced, read the withdrawn lineage | fresh sessions fenced (false positives) |",
                  "|---|---|---|---|"]
        for label, f in results["fence"].items():
            s = f["fenced_per_withdrawal"]
            share = f["share_that_touched_the_lineage"]
            lines.append(f"| {label} | {s['median']:.1f} ({s['min']}, {s['max']}) |"
                         f" {f['touched_the_lineage']} of {sum(f['terminated_by_kind_total'].values())}"
                         f" ({'n/a' if share is None else f'{share:.0%}'}) |"
                         f" {f['fresh_sessions_terminated']} of {3 * args.runs} |")
        lines.append("")
    if "overhead" in results:
        o = results["overhead"]
        lines += ["## Read overhead of the conjunct", "", f"The {args.first} arm ran first.", "",
                  "| Query | baseline ratio | baseline enforced ms | F1 ratio | F1 enforced ms (min, max) | consent lookups, both arms |",
                  "|---|---|---|---|---|---|"]
        by = {(a, q["query"]): q for a, qs in o.items() for q in qs}
        for name in QUERIES:
            b, f = by[("baseline", name)], by[("f1", name)]
            lines.append(f"| {name} | {b['ratio']:.2f}x | {b['enforced_median_ms']:.2f} | {f['ratio']:.2f}x |"
                         f" {f['enforced_median_ms']:.2f} ({f['enforced_min_ms']:.2f}, {f['enforced_max_ms']:.2f}) |"
                         f" {b['plan']['consent_lookup_loops']} / {f['plan']['consent_lookup_loops']} |")
        lines.append("")
    (out / "meta.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (out / "results.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
