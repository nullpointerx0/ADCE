"""The nine-step demonstration, end to end, no typing between steps.

    python -u demo/demo.py            all nine steps
    python -u demo/demo.py --from 4   resume at step 4 (steps 2 to 9 need step 1's database)
    python -u demo/demo.py --only 6   one step

Every query runs through the code on main: adce.db.session for adce_app,
adce.db.config for the connection strings. Nothing here changes the system.
Steps that create data (5) or erase it (7) clean up or roll back, so the
database is the seeded one again when each step ends and the script can be
run twice.

All data is synthetic.
"""

import argparse
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psycopg
from psycopg import errors

from adce.db import config
from adce.db.session import purpose_session
from adce.seed.generate import FIXTURE_ACTIVE, FIXTURE_WITHDRAWN

ROOT = Path(__file__).resolve().parents[1]
RULE = "=" * 78


def banner(number, title):
    print(f"\n{RULE}\nSTEP {number}. {title}\n{RULE}")


def show(role, purpose, statement, result):
    print(f"  role:    {role}")
    print(f"  purpose: {purpose}")
    print("  sql:     " + "\n           ".join(statement.strip().splitlines()))
    print(f"  result:  {result}\n")


def run(command, quiet=False):
    print(f"  $ {command}")
    started = time.monotonic()
    proc = subprocess.run(command, check=False, shell=True, cwd=ROOT,
                          capture_output=quiet, text=True)
    took = time.monotonic() - started
    if proc.returncode != 0:
        if quiet:
            print(proc.stdout[-3000:], proc.stderr[-3000:])
        sys.exit(f"  FAILED ({proc.returncode}) after {took:.1f}s: {command}")
    print(f"    ok, {took:.1f}s")
    return proc


def superuser():
    return psycopg.connect(config.superuser_dsn(), autocommit=True)


def lineage_of(handle):
    with superuser() as conn:
        return conn.execute(
            "SELECT a.lineage_id FROM consent.consent_artefact a"
            " JOIN consent.data_principal p USING (principal_id)"
            " WHERE p.cm_handle = %s AND a.supersedes_id IS NULL", (handle,)).fetchone()[0]


# --- step 1 ---------------------------------------------------------------

def step1():
    banner(1, "From empty volumes: reset, up, migrate, seed, test")
    print("  Images are prebuilt; --no-build means no network is needed.\n")
    run("python docker/stack_down.py -v", quiet=True)  # every profile, and non-zero if anything is left
    Path("seed/anchor_keys").mkdir(parents=True, exist_ok=True)  # see the Makefile's up target
    run("docker compose up -d --no-build --wait", quiet=True)
    run("make migrate", quiet=True)
    run("make seed", quiet=True)
    proc = run("python -m pytest tests/unit tests/adversarial tests/integration -q"
               " -p no:cacheprovider", quiet=True)
    print("  " + proc.stdout.strip().splitlines()[-1])


# --- step 2 ---------------------------------------------------------------

SAME_SQL = """
SELECT count(*) AS rows, min(txn_id) AS first_txn, sum(amount) AS total
FROM app.txn WHERE lineage_id = %(lineage)s
"""


def step2():
    banner(2, "Same SQL, two purposes")
    lineage = lineage_of(FIXTURE_ACTIVE)
    print(f"  Principal {FIXTURE_ACTIVE}: consent for LOAN_ASSESSMENT only.")
    print(f"  lineage = {lineage}\n")
    for purpose in ("LOAN_ASSESSMENT", "CROSS_SELL"):
        with purpose_session(config.app_dsn(), purpose) as conn:
            role = conn.execute("SELECT current_user").fetchone()[0]
            row = conn.execute(SAME_SQL, {"lineage": lineage}).fetchone()
        show(role, purpose, SAME_SQL, f"rows={row[0]} first_txn={row[1]} total={row[2]}")


# --- step 3 ---------------------------------------------------------------

def step3():
    banner(3, "No purpose declared: zero rows, no error")
    statement = "SELECT count(*) FROM app.txn"
    with psycopg.connect(config.app_dsn()) as conn:
        role = conn.execute("SELECT current_user").fetchone()[0]
        setting = conn.execute("SELECT current_setting('app.purpose', true)").fetchone()[0]
        count = conn.execute(statement).fetchone()[0]
    show(role, f"none declared (current_setting returns {setting!r})", statement,
         f"{count} rows of the whole table, no error: fail closed")


# --- step 4 ---------------------------------------------------------------

def step4():
    banner(4, "The table owner is filtered too; the superuser is not")
    statement = "SELECT count(*) FROM app.txn"
    with psycopg.connect(config.owner_dsn(), autocommit=True) as conn:
        role, owns = conn.execute(
            "SELECT current_user, (SELECT tableowner FROM pg_tables"
            " WHERE schemaname = 'app' AND tablename = 'txn')").fetchone()
        forced = conn.execute(
            "SELECT relforcerowsecurity FROM pg_class WHERE oid = 'app.txn'::regclass"
        ).fetchone()[0]
        count = conn.execute(statement).fetchone()[0]
    print(f"  app.txn is owned by {owns}; relforcerowsecurity = {forced}")
    show(role, "none", statement, f"{count} rows: the owner's exemption is removed by FORCE")
    with superuser() as conn:
        role, is_super = conn.execute(
            "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()
        count = conn.execute(statement).fetchone()[0]
    show(role, "none", statement,
         f"{count} rows. rolsuper = {is_super}: a superuser bypasses row-level security."
         "\n           Known limitation, stated in docs/LIMITATIONS.md; the application never connects"
         " as one.")


# --- step 5 ---------------------------------------------------------------

ARTEFACT = """
INSERT INTO consent.consent_artefact
  (artefact_id, principal_id, fiduciary_id, cm_id, consent_start, consent_expiry,
   data_life_days, status, supersedes_id, source_doc_id, content_digest)
SELECT %(id)s, %(principal)s, (SELECT fiduciary_id FROM consent.data_fiduciary LIMIT 1),
       (SELECT cm_id FROM consent.consent_manager ORDER BY registration_no LIMIT 1),
       now() - interval '30 days', now() + interval '365 days', 3650, 'ACTIVE',
       %(supersedes)s, 'demo:' || %(id)s, repeat('0', 64)
"""
CATEGORIES = ("CONTACT_DETAILS", "ACCOUNT_DETAILS", "BANK_TRANSACTIONS")


def _artefact(conn, principal, purposes, supersedes=None):
    artefact = uuid.uuid4()
    conn.execute(ARTEFACT, {"id": artefact, "principal": principal, "supersedes": supersedes})
    for code in purposes:
        conn.execute("INSERT INTO consent.artefact_purpose VALUES (%s, %s)", (artefact, code))
    for code in CATEGORIES:
        conn.execute("INSERT INTO consent.artefact_category VALUES (%s, %s)", (artefact, code))
    return artefact


def _visible(purpose, lineage):
    statement = "SELECT count(*) FROM app.txn WHERE lineage_id = %(lineage)s"
    with purpose_session(config.app_dsn(), purpose) as conn:
        return statement, conn.execute(statement, {"lineage": lineage}).fetchone()[0]


def _drop(conn, principal):
    customers = "SELECT customer_id FROM app.customer WHERE principal_id = %(p)s"
    conn.execute(f"DELETE FROM app.txn WHERE account_id IN (SELECT account_id FROM app.account"
                 f" WHERE customer_id IN ({customers}))", {"p": principal})
    conn.execute(f"DELETE FROM app.account WHERE customer_id IN ({customers})", {"p": principal})
    conn.execute("DELETE FROM app.customer WHERE principal_id = %s", (principal,))
    conn.execute("DELETE FROM consent.consent_artefact WHERE principal_id = %s"
                 " AND supersedes_id IS NOT NULL", (principal,))
    conn.execute("DELETE FROM consent.consent_artefact WHERE principal_id = %s", (principal,))
    conn.execute("DELETE FROM consent.data_principal WHERE principal_id = %s", (principal,))


def step5():
    banner(5, "Supersession narrows purposes without rewriting a row")
    print("  The two artefacts are written directly by the superuser, standing in for the"
          "\n  Consent Manager, so this step needs only the database (signed ingestion over HTTP"
          "\n  is the page's ingestion panel and make smoke-http). The governed rows are written once.\n")
    principal = uuid.uuid4()
    with superuser() as conn:
        try:
            conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle)"
                         " VALUES (%s, %s)", (principal, f"demo-{principal}@testcm"))
            first = _artefact(conn, principal, ["LOAN_ASSESSMENT", "CROSS_SELL"])
            customer = conn.execute(
                "INSERT INTO app.customer (principal_id, full_name, phone, artefact_id,"
                " lineage_id) VALUES (%s, 'Synthetic Demo', '+91-00000-00000', %s, %s)"
                " RETURNING customer_id", (principal, first, first)).fetchone()[0]
            account = conn.execute(
                "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id,"
                " lineage_id) VALUES (%s, 'SAVINGS', current_date, %s, %s)"
                " RETURNING account_id", (customer, first, first)).fetchone()[0]
            for amount in ("100.00", "250.00", "75.50"):
                conn.execute("INSERT INTO app.txn (account_id, amount, txn_time,"
                             " merchant_category, artefact_id, lineage_id)"
                             " VALUES (%s, %s, now(), 'GROCERY', %s, %s)",
                             (account, amount, first, first))
            lineage = first
            print(f"  artefact 1 = {first}: LOAN_ASSESSMENT + CROSS_SELL")
            for purpose in ("LOAN_ASSESSMENT", "CROSS_SELL"):
                statement, n = _visible(purpose, lineage)
                show("adce_app", purpose, statement, f"{n} rows")
            sample = ("SELECT txn_id, xmin::text, ctid::text, artefact_id FROM app.txn"
                      " WHERE lineage_id = %s ORDER BY txn_id")
            before = conn.execute(sample, (lineage,)).fetchall()

            with conn.transaction():
                conn.execute("UPDATE consent.consent_artefact SET status = 'SUPERSEDED'"
                             " WHERE artefact_id = %s", (first,))
                second = _artefact(conn, principal, ["LOAN_ASSESSMENT"], supersedes=first)
            print(f"  artefact 2 = {second}: supersedes artefact 1, LOAN_ASSESSMENT only\n")
            for purpose in ("LOAN_ASSESSMENT", "CROSS_SELL"):
                statement, n = _visible(purpose, lineage)
                show("adce_app", purpose, statement, f"{n} rows")
            after = conn.execute(sample, (lineage,)).fetchall()
            print("  txn_id  xmin before -> after   ctid before -> after   artefact_id tag")
            for (txn, xmin0, ctid0, tag), (_, xmin1, ctid1, _) in zip(before, after, strict=True):
                print(f"  {txn:<7} {xmin0:>6} -> {xmin1:<9} {ctid0:>8} -> {ctid1:<10} {tag}")
            print(f"\n  unchanged: {before == after}. No row was rewritten; the rows still name"
                  " artefact 1,\n  and the policy follows the lineage to its ACTIVE artefact.")
        finally:
            _drop(conn, principal)


# --- step 6 ---------------------------------------------------------------

INSERT = """
INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)
VALUES (%(account)s, 999.00, now(), 'TRAVEL', %(lineage)s, %(lineage)s)
"""


def step6():
    banner(6, "Insert into a lineage that does not cover the declared purpose")
    lineage = lineage_of(FIXTURE_ACTIVE)
    with superuser() as conn:
        account = conn.execute("SELECT account_id FROM app.account WHERE lineage_id = %s"
                               " ORDER BY account_id LIMIT 1", (lineage,)).fetchone()[0]
    print(f"  {FIXTURE_ACTIVE}'s lineage covers LOAN_ASSESSMENT only. account = {account}\n")
    params = {"account": account, "lineage": lineage}
    for purpose in ("CROSS_SELL", "LOAN_ASSESSMENT"):
        try:
            with purpose_session(config.app_dsn(), purpose) as conn:
                conn.execute(INSERT, params)
                raise _Rollback("inserted 1 row")  # leaving the block rolls it back
        except errors.InsufficientPrivilege as exc:
            result = f"REFUSED, SQLSTATE {exc.sqlstate}: {exc.diag.message_primary}"
        except _Rollback as done:
            result = f"{done} (the non-vacuity check; rolled back)"
        show("adce_app", purpose, INSERT % {"account": account, "lineage": f"'{lineage}'"},
             result)


class _Rollback(Exception):
    pass


# --- step 7 ---------------------------------------------------------------

ERASE_ORDER = ("txn", "loan_application", "account", "customer")


def step7():
    banner(7, "The lifecycle role: erases withdrawn data only, reads no personal data")
    for label, handle in (("withdrawn", FIXTURE_WITHDRAWN), ("active", FIXTURE_ACTIVE)):
        lineage = lineage_of(handle)
        print(f"  {label} lineage {lineage} ({handle})")
        with psycopg.connect(config.lifecycle_dsn()) as conn:
            role = conn.execute("SELECT current_user").fetchone()[0]
            counts = {t: conn.execute(f"DELETE FROM app.{t} WHERE lineage_id = %s",
                                      (lineage,)).rowcount for t in ERASE_ORDER}
            conn.rollback()
        show(role, "none (the role has none)",
             "DELETE FROM app.<table> WHERE lineage_id = %(lineage)s   -- txn, loan, account,"
             " customer", f"{counts}  (rolled back, so the demo can be rerun)")
    statement = "SELECT full_name, phone FROM app.customer LIMIT 1"
    with psycopg.connect(config.lifecycle_dsn()) as conn:
        try:
            conn.execute(statement)
            result = "READ SUCCEEDED (unexpected)"
        except errors.InsufficientPrivilege as exc:
            result = f"REFUSED, SQLSTATE {exc.sqlstate}: {exc.diag.message_primary}"
    show("adce_lifecycle", "none", statement, result)


# --- step 8 ---------------------------------------------------------------

TOGGLE = """
SELECT DISTINCT lineage_id FROM app.txn
WHERE lineage_id IN (%(loan)s, %(cross)s)
  AND set_config('app.purpose',
        CASE current_setting('app.purpose') WHEN 'LOAN_ASSESSMENT' THEN 'CROSS_SELL'
             ELSE 'LOAN_ASSESSMENT' END, true) IS NOT NULL
"""
CROSS_ONLY = """
SELECT a.lineage_id FROM consent.consent_artefact a
WHERE a.status = 'ACTIVE' AND now() BETWEEN a.consent_start AND a.consent_expiry
  AND (SELECT array_agg(purpose_code) FROM consent.artefact_purpose ap
       WHERE ap.artefact_id = a.artefact_id) = ARRAY['CROSS_SELL']
  AND EXISTS (SELECT 1 FROM app.txn t WHERE t.lineage_id = a.lineage_id
              AND t.collected_at + make_interval(days => a.data_life_days) > now())
ORDER BY a.lineage_id LIMIT 1
"""


def step8():
    banner(8, "A5b: switching purpose row by row inside one statement")
    loan = lineage_of(FIXTURE_ACTIVE)
    with superuser() as conn:
        cross = conn.execute(CROSS_ONLY).fetchone()[0]
    print(f"  LOAN_ASSESSMENT-only lineage {loan}\n  CROSS_SELL-only lineage      {cross}")
    print("  The statement flips app.purpose on every row it evaluates.\n")
    params = {"loan": loan, "cross": cross}
    names = {loan: "loan lineage", cross: "cross-sell lineage"}

    print("  BEFORE the fix: set_config granted back, inside a rolled-back transaction")
    with superuser() as conn, conn.transaction(force_rollback=True):
        conn.execute("GRANT EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean)"
                     " TO adce_app")
        conn.execute("SET LOCAL ROLE adce_app")
        conn.execute("SET LOCAL app.purpose = 'LOAN_ASSESSMENT'")
        reached = [names[r[0]] for r in conn.execute(TOGGLE, params).fetchall()]
    show("adce_app (+ set_config)", "LOAN_ASSESSMENT", TOGGLE,
         f"reached {sorted(reached)}: one statement, rows under two purposes")

    print("  AFTER the fix, as deployed: runtime roles cannot execute set_config")
    try:
        with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
            conn.execute(TOGGLE, params).fetchall()
        result = "RAN (unexpected)"
    except errors.InsufficientPrivilege as exc:
        result = f"REFUSED, SQLSTATE {exc.sqlstate}: {exc.diag.message_primary}"
    show("adce_app", "LOAN_ASSESSMENT", TOGGLE, result)


# --- step 9 ---------------------------------------------------------------

def step9():
    banner(9, "The policy's artefact lookup: index-only scan, zero heap fetches")
    with superuser() as conn:
        conn.execute("VACUUM (ANALYZE) consent.consent_artefact, consent.artefact_purpose,"
                     " consent.artefact_category, app.txn")
    print("  VACUUM (ANALYZE) first, so the visibility map is current: the best case,"
          "\n  stated as such (EVALUATION_V2.md). No timings are claimed here.\n")
    statement = "EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, SUMMARY OFF) SELECT count(*) FROM app.txn"
    with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
        plan = [r[0] for r in conn.execute(statement).fetchall()]
    print(f"  role: adce_app   purpose: LOAN_ASSESSMENT\n  sql:  {statement}\n")
    for line in plan:
        mark = ">>" if ("Index Only Scan" in line or "Heap Fetches" in line) else "  "
        print(f"  {mark} {line}")


STEPS = {1: step1, 2: step2, 3: step3, 4: step4, 5: step5, 6: step6, 7: step7, 8: step8,
         9: step9}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=1)
    parser.add_argument("--only", type=int)
    args = parser.parse_args()
    os.chdir(ROOT)
    print("ADCE demonstration. All data is synthetic.")
    chosen = [args.only] if args.only else [n for n in STEPS if n >= args.start]
    started = time.monotonic()
    for number in chosen:
        STEPS[number]()
    print(f"\n{RULE}\nDone: steps {chosen[0]} to {chosen[-1]} in {time.monotonic() - started:.0f}s")


if __name__ == "__main__":
    main()
