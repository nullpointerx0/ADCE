"""Six scenarios, each denial beside its positive control.

    python -u demo/scenarios.py              all six (a to f)
    python -u demo/scenarios.py --only c     one

Additive to demo/demo.py, which is unchanged and is imported only for its
helpers. Needs the database step 1 of `make demo` leaves (migrated, seeded).
Any state the seed does not contain is created here, at run time, and
removed before the scenario ends. All data is synthetic.
"""

import argparse
import json
import time
import uuid
from pathlib import Path

import demo as base  # demo/demo.py, for its helpers
from adce.db import config
from adce.db.session import purpose_session
from adce.ingest.signing import CmKey, InMemoryRegistry, Rejected, verify
from adce.seed.generate import (
    FIXTURE_ACTIVE,
    FIXTURE_NO_LOAN_DETAILS,
    FIXTURE_PAST_DATA_LIFE,
)

ROOT = Path(__file__).resolve().parents[1]
show, superuser, lineage_of = base.show, base.superuser, base.lineage_of


def banner(key, title):
    print(f"\n{base.RULE}\nSCENARIO {key}. {title}\n{base.RULE}")


def read(purpose, statement, params):
    with purpose_session(config.app_dsn(), purpose) as conn:
        cur = conn.execute(statement, params)
        return [d.name for d in cur.description], cur.fetchall()


def rows_text(names, rows, limit=4):
    if not rows:
        return "0 rows"
    lines = [" | ".join(names)] + [" | ".join(str(v) for v in r) for r in rows[:limit]]
    more = f"\n           ... {len(rows)} rows" if len(rows) > limit else f"\n           ({len(rows)} rows)"
    return "\n           ".join(lines) + more


# --- a ---------------------------------------------------------------------

JOIN = """
SELECT c.full_name, a.account_id, a.account_type,
       count(t.txn_id) AS txns, sum(t.amount) AS total
FROM app.customer c
JOIN app.account a ON a.customer_id = c.customer_id
JOIN app.txn t     ON t.account_id = a.account_id
WHERE c.lineage_id = %(lineage)s
GROUP BY c.full_name, a.account_id, a.account_type
ORDER BY a.account_id
"""


def scenario_a():
    banner("a", "A three-table join, under two purposes (FR3.5)")
    lineage = lineage_of(FIXTURE_ACTIVE)
    print(f"  {FIXTURE_ACTIVE}: consent for LOAN_ASSESSMENT only. lineage = {lineage}\n")
    for purpose in ("LOAN_ASSESSMENT", "CROSS_SELL"):
        names, rows = read(purpose, JOIN, {"lineage": lineage})
        show("adce_app", purpose, JOIN, rows_text(names, rows))
    print("  Every table in the join is filtered by its own policy; the join cannot\n"
          "  reach a row any one of them hides.")


# --- b ---------------------------------------------------------------------

WRITES = [
    ("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,"
     " artefact_id, lineage_id)\nVALUES (%(account)s, 42.00, now(), 'GROCERY',"
     " %(lineage)s, %(lineage)s) RETURNING txn_id, amount"),
    "UPDATE app.txn SET amount = 43.00 WHERE txn_id = %(txn)s RETURNING txn_id, amount",
    "DELETE FROM app.txn WHERE txn_id = %(txn)s RETURNING txn_id",
]


def scenario_b():
    banner("b", "The write path succeeding under a covering purpose")
    lineage = lineage_of(FIXTURE_ACTIVE)
    with superuser() as conn:
        account = conn.execute("SELECT min(account_id) FROM app.account WHERE lineage_id = %s",
                               (lineage,)).fetchone()[0]
    print(f"  {FIXTURE_ACTIVE}'s lineage, account {account}. One transaction, rolled back"
          " at the end.\n")
    params = {"account": account, "lineage": lineage}
    try:
        with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
            for statement in WRITES:
                cur = conn.execute(statement, params)
                result = cur.fetchall()
                params["txn"] = params.get("txn") or result[0][0]
                show("adce_app", "LOAN_ASSESSMENT", statement,
                     f"{cur.rowcount} row: {result}")
            raise base._Rollback
    except base._Rollback:
        pass
    print("  The same UPDATE on the same lineage under CROSS_SELL:")
    statement = "UPDATE app.txn SET amount = amount WHERE lineage_id = %(lineage)s"
    try:
        with purpose_session(config.app_dsn(), "CROSS_SELL") as conn:
            n = conn.execute(statement, params).rowcount
            raise base._Rollback
    except base._Rollback:
        pass
    show("adce_app", "CROSS_SELL", statement,
         f"{n} rows updated, no error: the rows are not visible to update."
         "\n           (An INSERT is refused outright: step 6.)")


# --- c ---------------------------------------------------------------------

TABLES = ["customer", "account", "txn", "loan_application"]


def scenario_c():
    banner("c", "Category denial, fixture F6: covered tables visible, one table not")
    lineage = lineage_of(FIXTURE_NO_LOAN_DETAILS)
    with superuser() as conn:
        categories = [r[0] for r in conn.execute(
            "SELECT category_code FROM consent.artefact_category WHERE artefact_id = %s"
            " ORDER BY 1", (lineage,))]
        truth = {t: conn.execute(f"SELECT count(*) FROM app.{t} WHERE lineage_id = %s",
                                 (lineage,)).fetchone()[0] for t in TABLES}
    print(f"  {FIXTURE_NO_LOAN_DETAILS}: ACTIVE, in window, LOAN_ASSESSMENT."
          f"\n  categories covered: {', '.join(categories)} (not LOAN_DETAILS)"
          f"\n  rows that exist (superuser, no RLS): {truth}\n")
    statement = "SELECT count(*) FROM app.<table> WHERE lineage_id = %(lineage)s"
    with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
        seen = {t: conn.execute(f"SELECT count(*) FROM app.{t} WHERE lineage_id = %s",
                                (lineage,)).fetchone()[0] for t in TABLES}
    show("adce_app", "LOAN_ASSESSMENT (one session, one purpose)", statement,
         f"{seen}")
    print("  loan_application is DECISIONS.md D2's LOAN_DETAILS table, and this artefact does"
          "\n  not cover it. Until 2026-11-01 the installed policies had no category condition"
          "\n  and these loan rows were readable.")


# --- d ---------------------------------------------------------------------

def scenario_d():
    banner("d", "Data life per row: same artefact, an old row hidden, a new row visible")
    lineage = lineage_of(FIXTURE_PAST_DATA_LIFE)
    with superuser() as conn:
        status, start, expiry, life = conn.execute(
            "SELECT status, consent_start::date, consent_expiry::date, data_life_days"
            " FROM consent.consent_artefact WHERE artefact_id = %s", (lineage,)).fetchone()
        account, oldest = conn.execute(
            "SELECT min(account_id), max(collected_at)::date FROM app.txn"
            " WHERE lineage_id = %s", (lineage,)).fetchone()
        old = conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s",
                           (lineage,)).fetchone()[0]
    print(f"  {FIXTURE_PAST_DATA_LIFE}: status {status}, window {start} to {expiry},"
          f" data life {life} days.\n  {old} rows, the newest collected {oldest}:"
          f" every one older than {life} days.")
    print("  Adding one row collected now, as the superuser, removed at the end.\n")
    statement = ("SELECT count(*) AS rows, min(collected_at)::date AS oldest_visible"
                 " FROM app.txn WHERE lineage_id = %(lineage)s")
    with superuser() as conn:
        fresh = conn.execute(
            "INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,"
            " artefact_id, lineage_id) VALUES (%s, 10.00, now(), 'FUEL', %s, %s)"
            " RETURNING txn_id", (account, lineage, lineage)).fetchone()[0]
        try:
            _names, rows = read("LOAN_ASSESSMENT", statement, {"lineage": lineage})
            show("adce_app", "LOAN_ASSESSMENT", statement,
                 f"{rows[0][0]} row, collected {rows[0][1]}: the new one. The {old} old rows,"
                 "\n           under the same ACTIVE, in-window artefact, are past their"
                 " data life.")
        finally:
            conn.execute("DELETE FROM app.txn WHERE txn_id = %s", (fresh,))


# --- e ---------------------------------------------------------------------

def _principal_with_rows(conn, label):
    principal = uuid.uuid4()
    conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)",
                 (principal, f"demo-{label}-{principal}@testcm"))
    artefact = base._artefact(conn, principal, ["LOAN_ASSESSMENT"])
    customer = conn.execute(
        "INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id)"
        " VALUES (%s, %s, '+91-00000-00000', %s, %s) RETURNING customer_id",
        (principal, f"Synthetic {label}", artefact, artefact)).fetchone()[0]
    account = conn.execute(
        "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id, lineage_id)"
        " VALUES (%s, 'SAVINGS', current_date, %s, %s) RETURNING account_id",
        (customer, artefact, artefact)).fetchone()[0]
    for _ in range(3):
        conn.execute("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,"
                     " artefact_id, lineage_id) VALUES (%s, 20.00, now(), 'RENT', %s, %s)",
                     (account, artefact, artefact))
    return principal, artefact


def scenario_e():
    banner("e", "Withdrawal isolation: one principal withdraws, the other is untouched")
    print("  Two new principals, A and B, each with a LOAN_ASSESSMENT artefact and 3 rows in"
          "\n  app.txn, created as the superuser and removed at the end.\n")
    statement = ("SELECT lineage_id, count(*) FROM app.txn"
                 " WHERE lineage_id IN (%(a)s, %(b)s) GROUP BY lineage_id")
    with superuser() as conn:
        a = b = None
        try:
            a = _principal_with_rows(conn, "A")
            b = _principal_with_rows(conn, "B")
            params = {"a": a[1], "b": b[1]}
            label = {a[1]: "A", b[1]: "B"}

            def counts():
                _, rows = read("LOAN_ASSESSMENT", statement, params)
                found = {label[r[0]]: r[1] for r in rows}
                return {k: found.get(k, 0) for k in ("A", "B")}

            show("adce_app", "LOAN_ASSESSMENT", statement, f"before: {counts()}")
            conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN'"
                         " WHERE artefact_id = %s", (a[1],))
            print("  A withdraws (the superuser stands in for the Consent Manager here; the signed"
                  " route is the page's withdrawal panel).\n")
            show("adce_app", "LOAN_ASSESSMENT", statement, f"after:  {counts()}")
        finally:
            for p in (a, b):
                if p:
                    base._drop(conn, p[0])


# --- f ---------------------------------------------------------------------

VECTORS = ROOT / "tests" / "vectors" / "signing" / "vectors.json"


def scenario_f():
    banner("f", "Signature verification, through the committed vectors")
    print("  These run adce.ingest.signing.verify, the code the ingestion route calls, on the\n"
          "  committed vectors, against their registry of public keys. The same check over HTTP\n"
          "  is the page's ingestion panel and make smoke-http.\n")
    data = json.loads(VECTORS.read_text(encoding="utf-8"))
    reg = data["registry"]

    def when(v):
        from datetime import datetime
        return datetime.fromisoformat(v) if v else None

    registry = InMemoryRegistry(
        [CmKey(c["cm_id"], c["sig_alg"], c["public_key_pem"], when(c["key_valid_from"]),
               when(c["key_valid_to"])) for c in reg["consent_managers"]],
        reg["artefact_issuers"], reg["purposes"], reg["categories"])
    vectors = {v["id"]: v for v in data["vectors"]}
    base_doc = json.loads(vectors["V1"]["raw"])
    for vid in ("V1", "V4", "V6"):
        v = vectors[vid]
        doc = json.loads(v["raw"])
        changed = {k: doc[k] for k in doc if k != "signature" and doc[k] != base_doc.get(k)}
        try:
            verify(v["raw"], registry)
            outcome = "VERIFIES"
        except Rejected as r:
            outcome = f"{r.code} at step {r.step}: {r.detail}"
        print(f"  {vid}: {v['description']}")
        if changed:
            print(f"      differs from V1 in: {json.dumps(changed)}")
        print(f"      expected {v['expected']}{'' if v['step'] is None else ' at step '}"
              f"{v['step'] or ''}")
        print(f"      result   {outcome}\n")


SCENARIOS = {"a": scenario_a, "b": scenario_b, "c": scenario_c, "d": scenario_d,
             "e": scenario_e, "f": scenario_f}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=sorted(SCENARIOS))
    args = parser.parse_args()
    print("ADCE scenarios. All data is synthetic.")
    started = time.monotonic()
    for key in [args.only] if args.only else SCENARIOS:
        SCENARIOS[key]()
    print(f"\n{base.RULE}\nDone in {time.monotonic() - started:.0f}s")


if __name__ == "__main__":
    main()
