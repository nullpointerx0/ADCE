"""F3 measurements: what crypto-shredding costs on the read and write path (FEATURES_V2.md F3, test F3.7).

    python -m bench.f3 [--rows 1000] [--reps 10] [--uncached-rows 100]

One lineage with ``--rows`` customer rows, each with a plaintext ``phone`` and the designated column
``national_id_enc`` holding AES-256-GCM ciphertext under the lineage's key, in a transaction that rolls back (the key
store's test database is emptied afterwards). As ``adce_app`` under the purpose, on a connection that reads the rows
through row-level security as the application does:

- **plain**: ``SELECT phone``: the v1 read of a sensitive column.
- **encrypted, key cached**: ``SELECT national_id_enc`` and ``shred.decrypt`` each row; the lineage's data key is
  fetched from the key store once per process and cached; every decrypt still checks PostgreSQL for the destroyed flag.
- **encrypted, key not cached**: the same with the cache cleared before every row, so each row pays a key-store round
  trip. Run on ``--uncached-rows`` rows because it is slow.
- **write**: encrypting ``--rows`` values (``shred.encrypt``) against nothing.

Baseline: the plain read, same rows, same harness (gate G2, 2026-11-21: the v1-baseline tag cannot run this harness).
Seconds per row, median with min and max over the repetitions. Preliminary: one machine, one run of each cell.
Writes bench/results/<UTC timestamp>-f3/.
"""

import argparse
import json
import os
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from adce.crypto import shred
from adce.db import config as dbconfig
from bench import meta
from tests.helpers import drop_principal, make_lineage

ROOT = Path(__file__).resolve().parents[1]
PURPOSE = "LOAN_ASSESSMENT"
DATABASE = "adce_keys_bench"


def summary(samples):
    return {"n": len(samples), "median": statistics.median(samples), "min": min(samples), "max": max(samples)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--reps", type=int, default=10)
    parser.add_argument("--uncached-rows", type=int, default=100)
    args = parser.parse_args(argv)
    os.environ["ADCE_KEK"] = os.urandom(32).hex()
    os.environ["KEY_DATABASE"] = DATABASE
    shred.provision(dbconfig.anchor_admin_uri(), DATABASE)
    shred.reset(dbconfig.anchor_admin_uri(), DATABASE)
    out = ROOT / "bench" / "results" / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-f3")
    out.mkdir(parents=True)
    info = meta.collect({"seed": 20261005}, 0.0)
    info.pop("free_disk_gb_at_start", None)
    info.update(run=out.name, dataset=meta.dataset("default"), rows=args.rows, reps=args.reps, uncached_rows=args.uncached_rows)
    su = psycopg.connect(dbconfig.superuser_dsn())
    results: dict = {}
    made = make_lineage(su, [PURPOSE], txn_rows=1)
    su.commit()
    try:
        lineage = made["lineage_id"]
        principal = made["principal_id"]
        artefact = made["artefact_id"]
        with su.cursor() as cur:
            blobs = [shred.encrypt(su, lineage, f"ABCDE{i:05d}F") for i in range(args.rows)]
            cur.executemany(
                "INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id, national_id_enc)"
                " VALUES (%s, 'Bench', '+91-00000-00000', %s, %s, %s)", [(principal, artefact, lineage, b) for b in blobs])
        su.commit()
        plain, cached, uncached, writes = [], [], [], []
        for _ in range(args.reps):
            with psycopg.connect(dbconfig.app_dsn()) as app, app.transaction():
                app.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
                app.execute("SET LOCAL app.max_stale_seconds = '86400'")
                started = time.perf_counter()
                rows = app.execute("SELECT phone FROM app.customer WHERE lineage_id = %s AND national_id_enc IS NOT NULL", (lineage,)).fetchall()
                plain.append((time.perf_counter() - started) / len(rows))
                started = time.perf_counter()
                fetched = app.execute("SELECT lineage_id, national_id_enc FROM app.customer WHERE lineage_id = %s AND national_id_enc IS NOT NULL", (lineage,)).fetchall()
                values = [shred.decrypt(app, lin, bytes(blob)) for lin, blob in fetched]
                cached.append((time.perf_counter() - started) / len(fetched))
                assert all(v is not None for v in values) and len(values) == args.rows, "the rows did not decrypt: the arm timed the wrong path"
                subset = fetched[:args.uncached_rows]
                started = time.perf_counter()
                for lin, blob in subset:
                    shred._cache.clear()
                    shred.decrypt(app, lin, bytes(blob))
                uncached.append((time.perf_counter() - started) / len(subset))
            started = time.perf_counter()
            for i in range(args.rows):
                shred.encrypt(su, lineage, f"ABCDE{i:05d}F")
            writes.append((time.perf_counter() - started) / args.rows)
            su.rollback()
        results = {"plain_read_s_per_row": summary(plain), "encrypted_cached_s_per_row": summary(cached),
                   "encrypted_uncached_s_per_row": summary(uncached), "encrypt_s_per_row": summary(writes)}
    finally:
        su.rollback()
        su.execute("DELETE FROM consent.lineage_key WHERE lineage_id = %s", (made["lineage_id"],))
        drop_principal(su, made["principal_id"])
        su.commit()
        su.close()
        shred.reset(dbconfig.anchor_admin_uri(), DATABASE)
    p, c, u, w = (results[k] for k in ("plain_read_s_per_row", "encrypted_cached_s_per_row", "encrypted_uncached_s_per_row", "encrypt_s_per_row"))
    lines = [f"# F3 measurements, {out.name}", "",
             (f"Commit `{info['git_commit'][:12]}`" + (" (working tree had uncommitted changes)" if info["git_dirty"] else "")
              + f"; PostgreSQL {info['postgresql']}; one lineage of {args.rows} customer rows read as `adce_app` under {PURPOSE} through row-level"
              f" security; {args.reps} repetitions ({args.uncached_rows} rows for the uncached arm). Baseline: the plain read of `phone` in the same"
              " harness (gate G2, 2026-11-21). Microseconds per row, median with min and max. Preliminary: one machine, one run of each cell."
              " Generated by `python -m bench.f3`."), "",
             "| Operation | us per row, median (min, max) | over the plain read |", "|---|---|---|"]
    for label, s in (("plain read of a text column", p), ("encrypted read, key cached", c), ("encrypted read, key fetched for every row", u),
                     ("encrypt a value (write path, key cached)", w)):
        lines.append(f"| {label} | {s['median'] * 1e6:.1f} ({s['min'] * 1e6:.1f}, {s['max'] * 1e6:.1f}) | {s['median'] / p['median']:.1f}x |")
    lines.append("")
    (out / "meta.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (out / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
