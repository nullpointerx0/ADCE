"""F2 measurements: what sealing the constraint channels closes, leaves and costs (FEATURES_V2.md F2).

    python -m bench.f2 [--probes 100] [--write-reps 15] [--rows 1000]

Two arms on the same data in the same harness: **v1**, the schema as it was before migration 028 (rebuilt inside
a transaction that always rolls back, from the undo SQL the planner registered), and **sealed**, the schema as
installed. Nothing is installed or left behind. The v1-baseline tag cannot run this harness (gate G2, 2026-11-21);
the v1 arm is main's schema with the seal undone.

1. **oracle success.** An attacker as ``adce_app``, with its purpose declared and one lineage of its own, probes
   for the existence of a row of another lineage it may not read. It sees only the outcome of its own statement
   (SQLSTATE, message line, constraint name, rowcount). For each probe kind it is given labelled examples first
   (it learns which outcome means "exists" and which "does not"), then classifies N further probes, half aimed at
   a hidden row and half at nothing. Accuracy 1.0 is a perfect oracle; 0.5 is a coin. Probe kinds: a primary key
   (INSERT with OVERRIDING SYSTEM VALUE, and ON CONFLICT DO NOTHING), a foreign key (INSERT, and UPDATE moving
   a row), and the delete direction (deleting a parent that has children the session cannot read), which F2 does
   not close and states as a residual one bit per attempt.
2. **write path (E3b).** Inserting transaction rows as ``adce_app``, in one rolled-back transaction per
   repetition, with the two arms interleaved so neither always goes first: one batch of ``--rows`` rows, and
   single-row inserts. Seconds, median with min and max, no percentiles.

Writes bench/results/<UTC timestamp>-f2/.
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
from adce.seal import planner
from bench import meta
from tests.helpers import drop_principal, insert_artefact, make_lineage

ROOT = Path(__file__).resolve().parents[1]
PURPOSE = "LOAN_ASSESSMENT"
PK = ("INSERT INTO app.txn (txn_id, account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
      " OVERRIDING SYSTEM VALUE VALUES (%s, %s, 1, now(), 'X', %s, %s)")
PLAIN = ("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
         " VALUES (%s, 1, now(), 'X', %s, %s)")


def outcome(conn, sql, params):
    """What the attacker sees of one statement, in a savepoint that is rolled back."""
    with conn.transaction(force_rollback=True):
        conn.execute("SET LOCAL ROLE adce_app")
        conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        conn.execute("SET LOCAL app.max_stale_seconds = '86400'")
        try:
            cur = conn.execute(sql, params)
            return ("ok", cur.rowcount, "")
        except psycopg.Error as exc:
            return (exc.sqlstate, str(exc).splitlines()[0], exc.diag.constraint_name or "")


def accuracy(train, test_hidden, test_free):
    """An attacker that learned the outcome of each label from ``train`` and classifies the rest.
    Outcomes are mapped to the label they were more often seen with; unseen ones are guessed 'free'."""
    seen = {}
    for label, signature in train:
        seen.setdefault(signature, {"hidden": 0, "free": 0})[label] += 1
    guess = lambda s: "hidden" if s in seen and seen[s]["hidden"] > seen[s]["free"] else "free"
    right = sum(guess(s) == "hidden" for s in test_hidden) + sum(guess(s) == "free" for s in test_free)
    return right / (len(test_hidden) + len(test_free))


def probe_kinds(su, mine, hidden, my_account, hidden_account, hidden_txns, children):
    """Each kind: a function giving the outcome for the 'hidden' and for the 'free' case, by index."""
    max_txn = su.execute("SELECT max(txn_id) FROM app.txn").fetchone()[0]
    my_txn = mine["txn_ids"][0]
    a, l = mine["artefact_id"], mine["lineage_id"]
    return {
        "primary key, INSERT": (lambda i: outcome(su, PK, (hidden_txns[i % len(hidden_txns)], my_account, a, l)),
                                lambda i: outcome(su, PK, (max_txn + 1_000_000 + i, my_account, a, l))),
        "primary key, ON CONFLICT DO NOTHING": (
            lambda i: outcome(su, PK + " ON CONFLICT DO NOTHING", (hidden_txns[i % len(hidden_txns)], my_account, a, l)),
            lambda i: outcome(su, PK + " ON CONFLICT DO NOTHING", (max_txn + 2_000_000 + i, my_account, a, l))),
        "foreign key, INSERT": (lambda i: outcome(su, PLAIN, (hidden_account, a, l)),
                                lambda i: outcome(su, PLAIN, (-1 - i, a, l))),
        "foreign key, UPDATE": (lambda i: outcome(su, "UPDATE app.txn SET account_id = %s WHERE txn_id = %s", (hidden_account, my_txn)),
                                lambda i: outcome(su, "UPDATE app.txn SET account_id = %s WHERE txn_id = %s", (-1 - i, my_txn))),
        "delete a parent (residual, not closed)": (
            lambda i: outcome(su, "DELETE FROM app.account WHERE account_id = %s", (children["with"],)),
            lambda i: outcome(su, "DELETE FROM app.account WHERE account_id = %s", (children["without"],))),
    }


def run_oracles(su, probes, arm, fixtures) -> dict:
    results = {}
    with su.transaction(force_rollback=True):
        if arm == "v1":
            for statement in planner.unseal_sql():
                su.execute(statement)
        kinds = probe_kinds(su, **fixtures)
        for name, (hit, miss) in kinds.items():
            train = [("hidden", hit(i)) for i in range(5)] + [("free", miss(i)) for i in range(5)]
            test_hidden = [hit(i + 5) for i in range(probes // 2)]
            test_free = [miss(i + 5) for i in range(probes // 2)]
            signatures = {}
            for s in [x for _, x in train] + test_hidden + test_free:
                signatures[json.dumps(s)] = signatures.get(json.dumps(s), 0) + 1
            results[name] = {"accuracy": accuracy(train, test_hidden, test_free), "probes": probes,
                             "hidden_outcome": test_hidden[0], "free_outcome": test_free[0],
                             "distinct_outcomes": len(signatures)}
    return results


def make_fixtures(su, principals):
    mine = make_lineage(su, [PURPOSE])
    hidden = make_lineage(su, ["CROSS_SELL"], txn_rows=40)
    split = uuid_lineage_with_children(su, principals)
    su.commit()
    acct = lambda lin: su.execute("SELECT account_id FROM app.txn WHERE txn_id = %s", (lin["txn_ids"][0],)).fetchone()[0]
    principals += [mine["principal_id"], hidden["principal_id"]]
    return {"mine": mine, "hidden": hidden, "my_account": acct(mine), "hidden_account": acct(hidden),
            "hidden_txns": hidden["txn_ids"], "children": split}


def uuid_lineage_with_children(su, principals):
    """A lineage covering ACCOUNT_DETAILS but not BANK_TRANSACTIONS: an account with transactions it cannot read, and one without."""
    import uuid

    principal = uuid.uuid4()
    su.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)", (principal, f"bench-{principal}@testcm"))
    artefact = insert_artefact(su, principal, [PURPOSE], categories=["ACCOUNT_DETAILS", "CONTACT_DETAILS"])
    tag = (artefact, artefact)
    customer = su.execute("INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id)"
                          " VALUES (%s, 'B', '+91-0', %s, %s) RETURNING customer_id", (principal, *tag)).fetchone()[0]
    accounts = {}
    for key in ("with", "without"):
        accounts[key] = su.execute(
            "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id, lineage_id)"
            " VALUES (%s, 'SAVINGS', current_date, %s, %s) RETURNING account_id", (customer, *tag)).fetchone()[0]
    su.execute("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
               " VALUES (%s, 1, now(), 'X', %s, %s)", (accounts["with"], *tag))
    principals.append(principal)
    return accounts


def write_rep(su, arm, my_account, a, l, rows, singles) -> dict:
    with su.transaction(force_rollback=True):
        if arm == "v1":
            for statement in planner.unseal_sql():
                su.execute(statement)
        su.execute("SET LOCAL ROLE adce_app")
        su.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        su.execute("SET LOCAL app.max_stale_seconds = '86400'")
        started = time.perf_counter()
        with su.cursor() as cur:
            cur.executemany(PLAIN, [(my_account, a, l)] * rows)
        batch = time.perf_counter() - started
        per_row = []
        for _ in range(singles):
            t0 = time.perf_counter()
            su.execute(PLAIN, (my_account, a, l))
            per_row.append(time.perf_counter() - t0)
    return {"batch_s": batch, "single_median_s": statistics.median(per_row)}


def summary(samples):
    return {"n": len(samples), "median": statistics.median(samples), "min": min(samples), "max": max(samples)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--probes", type=int, default=100)
    parser.add_argument("--write-reps", type=int, default=15)
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--singles", type=int, default=200)
    args = parser.parse_args(argv)
    out = ROOT / "bench" / "results" / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-f2")
    out.mkdir(parents=True)
    info = meta.collect({"seed": 20261005}, 0.0)
    info.pop("free_disk_gb_at_start", None)
    info.update(run=out.name, dataset=meta.dataset("default"), probes=args.probes, write_reps=args.write_reps,
                batch_rows=args.rows, single_inserts=args.singles)
    principals, results = [], {}
    su = psycopg.connect(dbconfig.superuser_dsn())
    try:
        fixtures = make_fixtures(su, principals)
        results["oracle"] = {arm: run_oracles(su, args.probes, arm, fixtures) for arm in ("v1", "sealed")}
        a, l, acct = fixtures["mine"]["artefact_id"], fixtures["mine"]["lineage_id"], fixtures["my_account"]
        reps = {"v1": [], "sealed": []}
        for i in range(args.write_reps):
            for arm in (("v1", "sealed") if i % 2 == 0 else ("sealed", "v1")):
                reps[arm].append(write_rep(su, arm, acct, a, l, args.rows, args.singles))
        results["write"] = {arm: {"batch_s": summary([r["batch_s"] for r in rs]),
                                  "single_median_s": summary([r["single_median_s"] for r in rs])} for arm, rs in reps.items()}
    finally:
        su.rollback()
        for principal in principals:
            drop_principal(su, principal)
        su.commit()
        su.close()
    lines = [f"# F2 measurements, {out.name}", "",
             (f"Commit `{info['git_commit'][:12]}`" + (" (working tree had uncommitted changes)" if info["git_dirty"] else "")
              + f"; default seed ({info['dataset']['txn_rows']} transactions), seed {info['seed']}; PostgreSQL {info['postgresql']}."
              f" {args.probes} probes per kind per arm after 10 labelled examples; {args.write_reps} write repetitions interleaved,"
              f" {args.rows}-row batches and {args.singles} single inserts. v1 arm: the schema before migration 028, rebuilt in a"
              " rolled-back transaction (gate G2, 2026-11-21: the v1-baseline tag cannot run this harness). Preliminary: one machine,"
              " one run of each cell. Generated by `python -m bench.f2`."), "",
             "## Oracle success (1.0 = perfect, 0.5 = a coin)", "",
             "| Probe | v1 accuracy | v1 outcomes (hidden / free) | sealed accuracy | sealed outcomes (hidden / free) |", "|---|---|---|---|---|"]
    fmt = lambda o: f"{o[0]} {o[1] if o[0] == 'ok' else o[1][:44]}"
    for name in results["oracle"]["v1"]:
        v, s = results["oracle"]["v1"][name], results["oracle"]["sealed"][name]
        lines.append(f"| {name} | {v['accuracy']:.2f} | {fmt(v['hidden_outcome'])} / {fmt(v['free_outcome'])} |"
                     f" {s['accuracy']:.2f} | {fmt(s['hidden_outcome'])} / {fmt(s['free_outcome'])} |")
    w = results["write"]
    lines += ["", "## Write path (E3b), seconds", "", "| Arm | batch of rows, median (min, max) | single insert, median of medians (min, max) |", "|---|---|---|"]
    for arm in ("v1", "sealed"):
        b, s = w[arm]["batch_s"], w[arm]["single_median_s"]
        lines.append(f"| {arm} | {b['median']:.4f} ({b['min']:.4f}, {b['max']:.4f}) | {s['median'] * 1000:.3f} ms ({s['min'] * 1000:.3f}, {s['max'] * 1000:.3f}) |")
    lines.append(f"\nSealed over v1: batch {w['sealed']['batch_s']['median'] / w['v1']['batch_s']['median']:.2f}x,"
                 f" single insert {w['sealed']['single_median_s']['median'] / w['v1']['single_median_s']['median']:.2f}x.\n")
    (out / "meta.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (out / "results.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
