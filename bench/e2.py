"""E2, the withdrawal path (docs/evaluation/EVALUATION.md E2; gate decision G2-11).

One run: ingest a fresh artefact through the real route, give its lineage
governed rows, open three readers, withdraw through the real route, and run
the erasure worker for that one task. Every instant is the database's own
``clock_timestamp()``, so all intervals are on one clock.

Readers, all as adce_app under LOAN_ASSESSMENT:

- **poller**: a new READ COMMITTED transaction per read, as fast as it can
  (with ``poll_interval_seconds`` between reads). Its first read returning
  zero rows gives L1 and L2.
- **long READ COMMITTED transaction**: opened and read before the
  withdrawal, then read again repeatedly inside the same transaction.
- **stale REPEATABLE READ transaction**: opened and read before the
  withdrawal (that read fixes its snapshot), then read repeatedly inside the
  same transaction for ``stale_reader_hold_seconds`` after the withdrawal
  returns, then committed. This is attack D2: its exposure is bounded only by
  how long it stays open, so the measured value is a lower bound equal to the
  hold time.

Metrics, in seconds:

- L1 exclusion: first zero read of the poller minus ``excludedAt`` (the
  clock read inside the withdrawal transaction just before commit).
- L2 visibility window: first zero read minus the instant just before the
  withdrawal request was sent.
- L3a erasure (primary): the erasure task's ``completed_at`` (read inside the
  erasure transaction just before commit) minus ``excludedAt``. Measured from
  withdrawal commit with the worker started immediately; in a deployment the
  worker's polling interval adds to it.
- L3b (dead tuples vacuumed) is not measured: VACUUM needs ownership or the
  MAINTAIN privilege, which adce_lifecycle does not hold. Stated as a
  limitation (gate decision G2-11).

Load: one client, otherwise idle. EVALUATION.md's load levels and withdrawal
rates are not measured; results are labelled accordingly.
"""

import csv
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import psycopg

from adce.db import config as dbconfig
from adce.ingest import signing
from adce.lifecycle import worker
from adce.seed import generate
from adce.seed.keys import KEYS_DIR, private_key_file

FMT = "%Y-%m-%dT%H:%M:%SZ"
PURPOSE = "LOAN_ASSESSMENT"
COUNT = "SELECT count(*), clock_timestamp() FROM app.txn WHERE lineage_id = %s"
PEPPER = "bench-pepper-not-a-secret"


def _seconds(a, b):
    return None if a is None or b is None else (a - b).total_seconds()


def _cm():
    from cryptography.hazmat.primitives import serialization

    with psycopg.connect(dbconfig.superuser_dsn()) as conn:
        cm_id = conn.execute("SELECT cm_id::text FROM consent.consent_manager"
                             " WHERE registration_no = 'TEST-CM-0001'").fetchone()[0]
        fiduciary = conn.execute("SELECT fiduciary_id::text FROM consent.data_fiduciary LIMIT 1").fetchone()[0]
    key = serialization.load_pem_private_key((KEYS_DIR / private_key_file("test_cm")).read_bytes(), None)
    return cm_id, fiduciary, key


def _artefact(cm_id, fiduciary, handle):
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=1)
    return {
        "docType": "CONSENT_ARTEFACT", "artefactId": str(uuid.uuid4()), "version": 1,
        "consentManager": {"cmId": cm_id, "handle": handle}, "principal": {"handle": handle},
        "fiduciary": {"fiduciaryId": fiduciary},
        "purposes": [{"code": PURPOSE, "text": "Assess a loan application"}],
        "categories": ["CONTACT_DETAILS", "ACCOUNT_DETAILS", "BANK_TRANSACTIONS", "LOAN_DETAILS"],
        "consentStart": start.strftime(FMT), "consentExpiry": (start + timedelta(days=365)).strftime(FMT),
        "dataLifeDays": 365,
    }


def _rows(lineage, artefact_id, handle, n):
    with psycopg.connect(dbconfig.superuser_dsn()) as su, su.transaction():
        principal = su.execute("SELECT principal_id FROM consent.data_principal WHERE cm_handle = %s",
                               (handle,)).fetchone()[0]
        when = datetime.now(UTC) - timedelta(hours=1)
        customer = su.execute(
            "INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id, collected_at)"
            " VALUES (%s, 'Bench Person', '+91-00000-00000', %s, %s, %s) RETURNING customer_id",
            (principal, artefact_id, lineage, when)).fetchone()[0]
        account = su.execute(
            "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id, lineage_id, collected_at)"
            " VALUES (%s, 'SAVINGS', '2026-01-01', %s, %s, %s) RETURNING account_id",
            (customer, artefact_id, lineage, when)).fetchone()[0]
        with su.cursor() as cur:
            cur.executemany(
                "INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id,"
                " collected_at) VALUES (%s, 10.00, %s, 'GROCERY', %s, %s, %s)",
                [(account, when, artefact_id, lineage, when)] * n)


def _app():
    return psycopg.connect(dbconfig.app_dsn())


def one_run(index, client, cm, cfg):
    cm_id, fiduciary, key = cm
    handle = f"bench-{uuid.uuid4().hex[:12]}@bench"
    doc = _artefact(cm_id, fiduciary, handle)
    response = client.post("/v1/artefacts", content=json.dumps(signing.sign(doc, key, "RS256")).encode())
    assert response.status_code == 201, response.text
    lineage, artefact_id = response.json()["lineageId"], doc["artefactId"]
    _rows(lineage, artefact_id, handle, cfg["txn_rows_per_lineage"])

    withdrawn = threading.Event()
    stop = threading.Event()
    poll, rc_long, rr = [], [], []
    hold = cfg["stale_reader_hold_seconds"]
    interval = cfg["poll_interval_seconds"]

    def poller():
        with _app() as conn:
            zeros, deadline = 0, time.monotonic() + 30
            while not stop.is_set() and time.monotonic() < deadline:
                with conn.transaction():
                    conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
                    poll.append(conn.execute(COUNT, (lineage,)).fetchone())
                if withdrawn.is_set() and poll[-1][0] == 0:
                    zeros += 1
                    if zeros >= 3:
                        return
                time.sleep(interval)

    def long_reader(conn, sink, until_zero):
        # The first read happened before the thread starts; keep reading in the
        # same transaction.
        deadline = None
        while True:
            row = conn.execute(COUNT, (lineage,)).fetchone()
            sink.append(row)
            if withdrawn.is_set():
                deadline = deadline or time.monotonic() + (hold if not until_zero else 30)
                if (until_zero and row[0] == 0) or time.monotonic() >= deadline:
                    return
            time.sleep(interval)

    rc_conn = psycopg.connect(dbconfig.app_dsn(), autocommit=True)
    rr_conn = psycopg.connect(dbconfig.app_dsn(), autocommit=True)
    for conn, sink, level in ((rc_conn, rc_long, "READ COMMITTED"), (rr_conn, rr, "REPEATABLE READ")):
        conn.execute(f"BEGIN ISOLATION LEVEL {level}")
        conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        sink.append(conn.execute(COUNT, (lineage,)).fetchone())  # fixes the RR snapshot here
    threads = [threading.Thread(target=poller),
               threading.Thread(target=long_reader, args=(rc_conn, rc_long, True)),
               threading.Thread(target=long_reader, args=(rr_conn, rr, False))]
    for t in threads:
        t.start()
    time.sleep(0.05)  # let the poller see the rows first

    with psycopg.connect(dbconfig.superuser_dsn()) as su:
        requested = su.execute("SELECT clock_timestamp()").fetchone()[0]
    wd = {"docType": "CONSENT_WITHDRAWAL", "withdrawalId": str(uuid.uuid4()), "targetArtefactId": artefact_id,
          "consentManager": {"cmId": cm_id, "handle": handle},
          "issuedAt": datetime.now(UTC).replace(microsecond=0).strftime(FMT)}
    response = client.post(f"/v1/artefacts/{artefact_id}/withdraw",
                           content=json.dumps(signing.sign(wd, key, "RS256")).encode())
    assert response.status_code == 202, response.text
    withdrawn.set()
    body = response.json()
    excluded = datetime.fromisoformat(body["excludedAt"])

    erased = worker.run_once(pepper=PEPPER, only=[body["erasureTaskId"]])
    with psycopg.connect(dbconfig.superuser_dsn()) as su:
        completed = su.execute("SELECT completed_at FROM consent.erasure_task WHERE task_id = %s",
                               (body["erasureTaskId"],)).fetchone()[0]

    for t in threads:
        t.join(timeout=40)
    stop.set()
    rr_conn.execute("COMMIT")
    rc_conn.execute("COMMIT")
    for conn in (rr_conn, rc_conn):
        conn.close()

    first_zero = next((t for n, t in poll if n == 0 and t >= excluded), None)
    rc_zero = next((t for n, t in rc_long if n == 0), None)
    rr_last_rows = max((t for n, t in rr if n > 0), default=None)
    rr_after_erasure = sum(1 for n, t in rr if n > 0 and completed and t > completed)
    return {
        "run": index,
        "cache": "cold" if index == 0 else "warm",
        "rows": cfg["txn_rows_per_lineage"],
        "L1_exclusion_s": _seconds(first_zero, excluded),
        "L2_visibility_s": _seconds(first_zero, requested),
        "rc_in_transaction_s": _seconds(rc_zero, excluded),
        "rr_stale_until_s": _seconds(rr_last_rows, excluded),
        "rr_hold_s": hold,
        "rr_reads_seeing_rows_after_erasure": rr_after_erasure,
        "L3a_erasure_s": _seconds(completed, excluded),
        "rows_erased": sum(erased[0].rows.values()) if erased else 0,
        "poll_reads": len(poll),
        "excluded_at": excluded.isoformat(),
        "first_zero_read_at": first_zero.isoformat() if first_zero else None,
        "poll_times": [t.isoformat() for _, t in poll],
    }


FIELDS = ["run", "cache", "rows", "L1_exclusion_s", "L2_visibility_s", "rc_in_transaction_s",
          "rr_stale_until_s", "rr_hold_s", "rr_reads_seeing_rows_after_erasure", "L3a_erasure_s",
          "rows_erased", "poll_reads", "excluded_at", "first_zero_read_at"]


def run(config, out, check) -> list[dict]:
    from fastapi.testclient import TestClient

    from adce.api.main import app

    cfg = config["e2"]
    cm = _cm()
    runs = []
    with TestClient(app) as client:
        for i in range(cfg["runs"]):
            check()
            runs.append(one_run(i, client, cm, cfg))
            print(f"E2 run {i + 1}/{cfg['runs']}: L1 {runs[-1]['L1_exclusion_s']:.4f}s"
                  f" L3a {runs[-1]['L3a_erasure_s']:.4f}s", flush=True)
    raw = out / "raw"
    raw.mkdir(exist_ok=True)
    with open(raw / "e2_runs.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(runs)
    (raw / "e2_trace.json").write_text(json.dumps(
        [{"run": r["run"], "excluded_at": r["excluded_at"], "poll_times": r["poll_times"]} for r in runs]),
        encoding="utf-8")
    return runs


def restore_seed(config) -> None:
    """Put the database back in its seeded state after the harness changed it."""
    generate.load(generate.build_dataset(config["seed"]), dbconfig.superuser_dsn())
