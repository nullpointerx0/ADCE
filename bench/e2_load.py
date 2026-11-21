"""E2 under load and at several withdrawal rates (EVALUATION.md E2).

    python -m bench.e2_load [--duration 60] [--rates 6,30,120]

Load: K client threads, each with its own adce_app connection under
LOAN_ASSESSMENT, reading the governed rows of the lineages that are about to
be withdrawn (count of one random lineage's transactions, with the database
clock). A fixed fraction of them (``--long-fraction``) are long readers: each
holds a REPEATABLE READ transaction open for ``--long-hold`` seconds, reading
repeatedly, then commits and opens the next. The rest open a new READ
COMMITTED transaction per read. Load levels: idle (0 clients), moderate and
saturated, chosen by a short calibration (throughput at 1, 2, 4, 8, 16 and 32
clients): saturated is the smallest count reaching 90% of the best
throughput, moderate the smallest reaching 50%.

Withdrawals: for each rate (per minute), lineages are prepared first (signed
artefact ingested in-process, 20 transactions each), then one withdrawal is
sent at each scheduled instant over ``--duration`` seconds, through the real
route in-process. For each: L1 (excludedAt to the first zero read of a new
transaction), and L3a (excludedAt to the erasure task's completion, the
worker run at once for that task). Stale reads: load-client reads that
returned rows of a lineage with a clock later than its excludedAt, split by
reader kind; excludedAt is read just before the commit, so short readers can
appear in the gap between that instant and the commit.

Every instant is the database's clock_timestamp(). Writes
bench/results/<UTC timestamp>-e2load/ (meta.json, raw CSVs, summary.json,
summary.md generated from the raw files) and reloads the default seed.
Preliminary: one machine; N per cell is rate times duration.
"""

import argparse
import csv
import json
import random
import shutil
import statistics
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from adce.db import config as dbconfig
from adce.ingest import signing
from adce.lifecycle import worker
from bench import e2, meta

ROOT = Path(__file__).resolve().parents[1]
PURPOSE = e2.PURPOSE
READ = "SELECT count(*), clock_timestamp() FROM app.txn WHERE lineage_id = %s"


class Load:
    """K reader threads over a shared, changing list of lineages."""

    def __init__(self, clients, long_fraction, long_hold, lineages):
        self.clients, self.long_hold = clients, long_hold
        self.long = round(clients * long_fraction)
        self.lineages = lineages  # list, read without a lock: a snapshot is fine
        self.stop = threading.Event()
        self.reads = []  # (client, kind, lineage, count, at)
        self.lock = threading.Lock()
        self.threads = []

    def _client(self, index):
        kind = "long_rr" if index < self.long else "short_rc"
        rng = random.Random(index)
        local = []
        with psycopg.connect(dbconfig.app_dsn(), autocommit=True) as conn:
            while not self.stop.is_set():
                level = "REPEATABLE READ" if kind == "long_rr" else "READ COMMITTED"
                conn.execute(f"BEGIN ISOLATION LEVEL {level}")
                conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
                until = time.monotonic() + (self.long_hold if kind == "long_rr" else 0)
                while True:
                    if not self.lineages:
                        break
                    lineage = rng.choice(self.lineages)
                    n, at = conn.execute(READ, (lineage,)).fetchone()
                    local.append((index, kind, lineage, n, at))
                    if kind == "short_rc" or time.monotonic() >= until or self.stop.is_set():
                        break
                conn.execute("COMMIT")
        with self.lock:
            self.reads.extend(local)

    def start(self):
        self.threads = [threading.Thread(target=self._client, args=(i,), daemon=True)
                        for i in range(self.clients)]
        for t in self.threads:
            t.start()

    def finish(self):
        self.stop.set()
        for t in self.threads:
            t.join(timeout=30)
        return self.reads


def calibrate(lineages, seconds, long_fraction, long_hold):
    results = {}
    for k in (1, 2, 4, 8, 16, 32):
        load = Load(k, 0.0, long_hold, lineages)  # throughput of plain readers
        load.start()
        time.sleep(seconds)
        results[k] = len(load.finish()) / seconds
    best = max(results.values())
    saturated = min(k for k, q in results.items() if q >= 0.9 * best)
    moderate = min(k for k, q in results.items() if q >= 0.5 * best)
    if moderate >= saturated:
        moderate = max(1, saturated // 2)
    return results, moderate, saturated


def prepare(client, cm, count, rows):
    cm_id, fiduciary, key = cm
    prepared = []
    for _ in range(count):
        handle = f"load-{uuid.uuid4().hex[:12]}@bench"
        doc = e2._artefact(cm_id, fiduciary, handle)
        response = client.post("/v1/artefacts", content=json.dumps(signing.sign(doc, key, "RS256")).encode())
        assert response.status_code == 201, response.text
        lineage = response.json()["lineageId"]
        e2._rows(lineage, doc["artefactId"], handle, rows)
        prepared.append({"handle": handle, "artefact_id": doc["artefactId"], "lineage": lineage})
    return prepared


def withdraw_one(client, cm, item):
    cm_id, _, key = cm
    wd = {"docType": "CONSENT_WITHDRAWAL", "withdrawalId": str(uuid.uuid4()),
          "targetArtefactId": item["artefact_id"], "consentManager": {"cmId": cm_id, "handle": item["handle"]},
          "issuedAt": datetime.now(UTC).replace(microsecond=0).strftime(e2.FMT)}
    response = client.post(f"/v1/artefacts/{item['artefact_id']}/withdraw",
                           content=json.dumps(signing.sign(wd, key, "RS256")).encode())
    assert response.status_code == 202, response.text
    body = response.json()
    excluded = datetime.fromisoformat(body["excludedAt"])
    first_zero, deadline = None, time.monotonic() + 30
    with psycopg.connect(dbconfig.app_dsn()) as conn:
        while first_zero is None and time.monotonic() < deadline:
            with conn.transaction():
                conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
                n, at = conn.execute(READ, (item["lineage"],)).fetchone()
            if n == 0 and at >= excluded:
                first_zero = at
    worker.run_once(pepper=e2.PEPPER, only=[body["erasureTaskId"]])
    with psycopg.connect(dbconfig.superuser_dsn()) as su:
        completed = su.execute("SELECT completed_at FROM consent.erasure_task WHERE task_id = %s",
                               (body["erasureTaskId"],)).fetchone()[0]
    return {"lineage": item["lineage"], "excluded_at": excluded,
            "L1_exclusion_s": e2._seconds(first_zero, excluded),
            "L3a_erasure_s": e2._seconds(completed, excluded)}


def cell(client, cm, level, clients, rate, duration, args, check):
    count = max(1, round(rate * duration / 60))
    prepared = prepare(client, cm, count, args.rows)
    lineages = [p["lineage"] for p in prepared]
    load = Load(clients, args.long_fraction, args.long_hold, lineages)
    load.start()
    time.sleep(1.0)  # let the readers reach steady state
    started = time.monotonic()
    interval = 60.0 / rate
    withdrawals = []
    for i, item in enumerate(prepared):
        target = started + i * interval
        if target > time.monotonic():
            time.sleep(target - time.monotonic())
        check()
        withdrawals.append(withdraw_one(client, cm, item))
    time.sleep(min(args.long_hold + 0.5, 3.0))  # let readers that predate the last withdrawal finish
    reads = load.finish()
    elapsed = time.monotonic() - started
    excluded = {w["lineage"]: w["excluded_at"] for w in withdrawals}
    stale = [r for r in reads if r[3] > 0 and r[4] > excluded[r[2]]]
    for w in withdrawals:
        mine = [r for r in stale if r[2] == w["lineage"]]
        w["stale_reads"] = len(mine)
        w["stale_until_s"] = e2._seconds(max(r[4] for r in mine), w["excluded_at"]) if mine else 0.0
        w["stale_reads_long_rr"] = sum(1 for r in mine if r[1] == "long_rr")
        short = [r for r in mine if r[1] == "short_rc"]
        w["stale_reads_short_rc"] = len(short)
        w["stale_until_short_rc_s"] = e2._seconds(max(r[4] for r in short), w["excluded_at"]) if short else None
    return {"level": level, "clients": clients, "long_clients": load.long, "rate_per_min": rate,
            "withdrawals": withdrawals, "load_reads": len(reads),
            "load_reads_per_s": len(reads) / elapsed if elapsed else 0, "elapsed_s": elapsed}


def dist(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0}
    return {"n": len(values), "median": statistics.median(values), "min": min(values), "max": max(values)}


def summarise(cells, calibration, info) -> tuple[dict, str]:
    rows = []
    for c in cells:
        w = c["withdrawals"]
        rows.append({"level": c["level"], "clients": c["clients"], "long_clients": c["long_clients"],
                     "rate_per_min": c["rate_per_min"], "n": len(w),
                     "load_reads_per_s": round(c["load_reads_per_s"], 1),
                     "L1_exclusion_s": dist([x["L1_exclusion_s"] for x in w]),
                     "L3a_erasure_s": dist([x["L3a_erasure_s"] for x in w]),
                     "withdrawals_with_stale_reads": sum(1 for x in w if x["stale_reads"]),
                     "stale_reads": sum(x["stale_reads"] for x in w),
                     "stale_reads_by_long_rr": sum(x["stale_reads_long_rr"] for x in w),
                     "stale_until_s": dist([x["stale_until_s"] for x in w if x["stale_reads"]]),
                     "stale_reads_by_short_rc": sum(x["stale_reads_short_rc"] for x in w),
                     "stale_until_short_rc_s": dist([x["stale_until_short_rc_s"] for x in w])})
    data = {"run": info["run"], "commit": info["git_commit"], "git_dirty": info["git_dirty"],
            "seed": info["seed"], "postgresql": info["postgresql"], "preliminary": True,
            "calibration_reads_per_s": calibration["reads_per_s"],
            "levels": calibration["levels"], "config": info["e2_load"], "cells": rows}
    def f(d, k):
        return "" if not d.get("n") else f"{d[k]:.4f}"
    lines = [f"# E2 under load, {info['run']}", "",
             (f"Commit `{info['git_commit'][:12]}`" + (" (working tree had uncommitted changes)" if info["git_dirty"] else "")
              + f"; seed {info['seed']}; PostgreSQL {info['postgresql']}; {info['platform']}, {info['cpu_count']} logical"
              " CPUs. **Preliminary**: one machine, one run per cell; N per cell is rate times duration. Medians"
              " with min and max, no percentiles. Seconds on the database clock. Generated by"
              " `python -m bench.e2_load` from `raw/`."), "",
             "Calibration, plain READ COMMITTED readers, reads per second: "
             + ", ".join(f"{k} clients {v:.0f}" for k, v in calibration["reads_per_s"].items())
             + f". Levels: idle 0, moderate {calibration['levels']['moderate']}, saturated"
             f" {calibration['levels']['saturated']} clients; {info['e2_load']['long_fraction']:.0%} of each level's"
             f" clients hold REPEATABLE READ transactions for {info['e2_load']['long_hold_s']} s.", "",
             ("| load | clients (long) | rate /min | N | load reads/s | L1 median | L1 min | L1 max |"
              " L3a median | L3a min | L3a max | withdrawals with stale reads | stale reads by long RR | long RR stale until, max s |"
              " stale reads by short RC | short RC stale until, max s |"),
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        su = r["stale_until_s"]
        lines.append(f"| {r['level']} | {r['clients']} ({r['long_clients']}) | {r['rate_per_min']} | {r['n']} |"
                     f" {r['load_reads_per_s']} | {f(r['L1_exclusion_s'], 'median')} | {f(r['L1_exclusion_s'], 'min')} |"
                     f" {f(r['L1_exclusion_s'], 'max')} | {f(r['L3a_erasure_s'], 'median')} | {f(r['L3a_erasure_s'], 'min')} |"
                     f" {f(r['L3a_erasure_s'], 'max')} | {r['withdrawals_with_stale_reads']} of {r['n']} |"
                     f" {r['stale_reads_by_long_rr']} | {f(su, 'max')} | {r['stale_reads_by_short_rc']} |"
                     f" {f(r['stale_until_short_rc_s'], 'max')} |")
    lines += ["", ("L1 is measured by a new transaction per read, so it shows how quickly a fresh query stops"
                   " seeing the rows under load. A stale read is a load-client read that returned rows with a"
                   " database clock later than the withdrawal's `excludedAt`. `excludedAt` is read inside the"
                   " withdrawal transaction just before it commits, so a short READ COMMITTED read whose snapshot"
                   " was taken in the gap between that instant and the commit counts as stale too; those are"
                   " reported separately, with their own maximum. Long REPEATABLE READ readers keep seeing the rows"
                   " until their transaction ends. Not measured: other long-transaction fractions, other hold"
                   " times, more than one run per cell."), ""]
    return data, "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--rates", default="6,30,120")
    parser.add_argument("--rows", type=int, default=20)
    parser.add_argument("--long-fraction", type=float, default=0.25)
    parser.add_argument("--long-hold", type=float, default=2.0)
    parser.add_argument("--calibration-seconds", type=float, default=3.0)
    parser.add_argument("--min-free-gb", type=float, default=10.0)
    args = parser.parse_args(argv)
    rates = [float(r) for r in args.rates.split(",")]

    def check():
        free = shutil.disk_usage(ROOT.anchor).free / 1e9
        if free < args.min_free_gb:
            raise RuntimeError(f"free disk {free:.1f} GB under {args.min_free_gb} GB; stopping")
        return free

    free = check()
    out = ROOT / "bench" / "results" / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-e2load")
    (out / "raw").mkdir(parents=True)
    info = meta.collect({"seed": 20261005}, free)
    info.update(run=out.name, e2_load={"duration_s": args.duration, "rates_per_min": rates, "rows": args.rows,
                                       "long_fraction": args.long_fraction, "long_hold_s": args.long_hold,
                                       "calibration_seconds": args.calibration_seconds})
    from fastapi.testclient import TestClient

    from adce.api.main import app

    cm = e2._cm()
    cells = []
    try:
        with TestClient(app) as client:
            pool = [p["lineage"] for p in prepare(client, cm, 20, args.rows)]
            reads, moderate, saturated = calibrate(pool, args.calibration_seconds, args.long_fraction, args.long_hold)
            calibration = {"reads_per_s": reads, "levels": {"idle": 0, "moderate": moderate, "saturated": saturated}}
            print(f"calibration {reads}; moderate {moderate}, saturated {saturated}", flush=True)
            for level, clients in calibration["levels"].items():
                for rate in rates:
                    c = cell(client, cm, level, clients, rate, args.duration, args, check)
                    cells.append(c)
                    l1 = dist([w["L1_exclusion_s"] for w in c["withdrawals"]])
                    print(f"{level} {clients} clients, {rate}/min: N {l1['n']}, L1 median {l1.get('median')}", flush=True)
    finally:
        e2.restore_seed({"seed": 20261005})
    fields = ["level", "clients", "rate_per_min", "lineage", "excluded_at", "L1_exclusion_s", "L3a_erasure_s",
              "stale_reads", "stale_reads_long_rr", "stale_until_s", "stale_reads_short_rc", "stale_until_short_rc_s"]
    with open(out / "raw" / "e2load_withdrawals.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for c in cells:
            for w in c["withdrawals"]:
                writer.writerow({**w, "level": c["level"], "clients": c["clients"], "rate_per_min": c["rate_per_min"],
                                 "excluded_at": w["excluded_at"].isoformat()})
    data, text = summarise(cells, calibration, info)
    (out / "meta.json").write_text(json.dumps(info, indent=2, default=str), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    (out / "summary.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
