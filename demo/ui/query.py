"""The query bar: a chosen purpose, principal and query, run as adce_app.

The result comes from the database. The outcome label beside it is worked
out separately, from consent state adce_app may read, to say which of five
cases the room is looking at. It is an explanation for the display only and
decides nothing: if it ever disagrees with what the database returned, the
page says so instead of hiding the disagreement.
"""

import psycopg
from psycopg import errors

from adce.db import config
from adce.db.session import purpose_session
from adce.seed.generate import (
    FIXTURE_ACTIVE,
    FIXTURE_EXPIRED,
    FIXTURE_NO_LOAN_DETAILS,
    FIXTURE_PAST_DATA_LIFE,
    FIXTURE_WITHDRAWN,
)

PURPOSES = ["LOAN_ASSESSMENT", "CROSS_SELL", "FRAUD_MONITORING", "NOT_A_PURPOSE", ""]
PRINCIPALS = {
    "active": (FIXTURE_ACTIVE, "active, LOAN_ASSESSMENT"),
    "withdrawn": (FIXTURE_WITHDRAWN, "withdrawn"),
    "f6": (FIXTURE_NO_LOAN_DETAILS, "F6: every category but LOAN_DETAILS"),
    "expired": (FIXTURE_EXPIRED, "artefact expired"),
    "past-life": (FIXTURE_PAST_DATA_LIFE, "rows past their 30-day data life"),
}
# With the large seed loaded (make seed-large), one pop-* principal per
# consent state is offered too, picked from the consent schema adce_app may
# read. Absent from the default seed, so the list is just the fixtures there.
SAMPLES = {
    "pop-active": ("active, every category", """a.status = 'ACTIVE' AND a.supersedes_id IS NULL
        AND clock_timestamp() BETWEEN a.consent_start AND a.consent_expiry AND a.data_life_days >= 365
        AND NOT EXISTS (SELECT 1 FROM consent.consent_artefact s WHERE s.supersedes_id = a.artefact_id)
        AND (SELECT count(*) FROM consent.artefact_category c WHERE c.artefact_id = a.artefact_id) = 4"""),
    "pop-withdrawn": ("withdrawn", "a.status = 'WITHDRAWN'"),
    "pop-expired": ("artefact expired", "a.status = 'ACTIVE' AND a.consent_expiry < clock_timestamp()"),
    "pop-past-life": ("rows past their data life", """a.status = 'ACTIVE' AND a.data_life_days < 365
        AND clock_timestamp() BETWEEN a.consent_start AND a.consent_expiry"""),
    "pop-superseded": ("superseded chain, current artefact active",
                       "a.status = 'ACTIVE' AND a.supersedes_id IS NOT NULL"),
    "pop-no-loans": ("F6 shape: no LOAN_DETAILS", """a.status = 'ACTIVE' AND a.supersedes_id IS NULL
        AND clock_timestamp() BETWEEN a.consent_start AND a.consent_expiry AND a.data_life_days >= 365
        AND NOT EXISTS (SELECT 1 FROM consent.artefact_category c WHERE c.artefact_id = a.artefact_id
                        AND c.category_code = 'LOAN_DETAILS')
        AND EXISTS (SELECT 1 FROM consent.artefact_category c WHERE c.artefact_id = a.artefact_id
                    AND c.category_code = 'BANK_TRANSACTIONS')"""),
}
PAST_LIFE = {"past-life", "pop-past-life"}


def principals():
    """The fixtures, plus one large-seed principal per state when it is loaded."""
    found = dict(PRINCIPALS)
    with psycopg.connect(config.app_dsn()) as conn:
        for key, (description, where) in SAMPLES.items():
            row = conn.execute(
                "SELECT min(p.cm_handle) FROM consent.consent_artefact a"
                " JOIN consent.data_principal p USING (principal_id)"
                f" WHERE p.cm_handle LIKE 'pop-%%' AND {where}").fetchone()
            if row[0]:
                found[key] = (row[0], f"large seed: {description}")
    return found


# Each governed table's category, as migration 016 sets it. adce_app cannot
# read consent.table_category (migration 019), and the label is display only.
CATEGORY = {"customer": "CONTACT_DETAILS", "account": "ACCOUNT_DETAILS",
            "txn": "BANK_TRANSACTIONS", "loan_application": "LOAN_DETAILS"}

QUERIES = {
    "txn": ("Read app.txn", ["txn"],
            ("SELECT txn_id, txn_time::date AS day, amount, merchant_category\n"
            "FROM app.txn WHERE lineage_id = %(lineage)s ORDER BY txn_id")),
    "customer": ("Read app.customer", ["customer"],
                 ("SELECT customer_id, full_name, phone\n"
                 "FROM app.customer WHERE lineage_id = %(lineage)s")),
    "account": ("Read app.account", ["account"],
                ("SELECT account_id, account_type, opened_on\n"
                "FROM app.account WHERE lineage_id = %(lineage)s")),
    "loan": ("Read app.loan_application", ["loan_application"],
             ("SELECT application_id, amount_requested, status\n"
             "FROM app.loan_application WHERE lineage_id = %(lineage)s")),
    "join": ("Join customer, account, txn", ["customer", "account", "txn"],
             ("SELECT c.full_name, a.account_type, count(t.txn_id) AS txns,\n"
             "       sum(t.amount) AS total\n"
             "FROM app.customer c\n"
             "JOIN app.account a ON a.customer_id = c.customer_id\n"
             "JOIN app.txn t     ON t.account_id = a.account_id\n"
             "WHERE c.lineage_id = %(lineage)s\n"
             "GROUP BY c.full_name, a.account_type")),
    "insert": ("INSERT a customer row (rolled back)", ["customer"],
               ("INSERT INTO app.customer (principal_id, full_name, phone,\n"
               "                          artefact_id, lineage_id)\n"
               "VALUES (%(principal)s, 'Synthetic Insert', '+91-00000-00000',\n"
               "        %(artefact)s, %(lineage)s)\n"
               "RETURNING customer_id")),
    "update": ("UPDATE app.customer (rolled back)", ["customer"],
               ("UPDATE app.customer SET phone = phone\n"
               "WHERE lineage_id = %(lineage)s RETURNING customer_id")),
    "delete": ("DELETE from app.txn (rolled back)", ["txn"],
               "DELETE FROM app.txn WHERE lineage_id = %(lineage)s RETURNING txn_id"),
}
WRITES = {"insert", "update", "delete"}

CONSENT = """
SELECT a.artefact_id, a.lineage_id, a.status::text, a.consent_start, a.consent_expiry,
       a.data_life_days,
       a.status = 'ACTIVE' AND clock_timestamp() >= a.consent_start
         AND clock_timestamp() < a.consent_expiry AS applicable,
       ARRAY(SELECT purpose_code FROM consent.artefact_purpose ap
             WHERE ap.artefact_id = a.artefact_id ORDER BY 1) AS purposes,
       ARRAY(SELECT category_code FROM consent.artefact_category ac
             WHERE ac.artefact_id = a.artefact_id ORDER BY 1) AS categories,
       p.principal_id
FROM consent.consent_artefact a JOIN consent.data_principal p USING (principal_id)
WHERE p.cm_handle = %s
ORDER BY a.ingested_at DESC
"""


def consent_state(handle):
    with psycopg.connect(config.app_dsn()) as conn:
        artefacts = conn.execute(CONSENT, (handle,)).fetchall()
        registered = {r[0] for r in conn.execute("SELECT purpose_code FROM consent.purpose")}
    return artefacts, registered


def label(purpose, tables, artefacts, registered):
    """(case, explanation). One of five cases."""
    if not purpose:
        return "NO_PURPOSE", "No purpose declared: the session states no reason, so nothing is visible (fail closed)."
    if purpose not in registered:
        return "UNKNOWN_PURPOSE", (f"{purpose} is not a purpose this fiduciary registers. Declaring it is"
                                   " allowed; it matches no artefact (FR3.4).")
    live = [a for a in artefacts if a[6]]
    if not live:
        latest = artefacts[0]
        why = (f"status {latest[2]}" if latest[2] != "ACTIVE"
               else f"window {latest[3]:%Y-%m-%d} to {latest[4]:%Y-%m-%d} has ended")
        return "NO_APPLICABLE_ARTEFACT", f"This principal has no ACTIVE, in-window artefact ({why})."
    a = live[0]
    if purpose not in a[7]:
        return "NOT_COVERED", (f"The artefact covers {', '.join(a[7])}, not {purpose}. The purpose is"
                               " known; this consent does not include it.")
    missing = [CATEGORY[t] for t in tables if CATEGORY[t] not in a[8]]
    if missing:
        return "NOT_COVERED", (f"The artefact covers {purpose} but not the data category"
                               f" {', '.join(sorted(set(missing)))} (DECISIONS.md D2).")
    return "COVERED", (f"The artefact covers {purpose} and {', '.join(sorted({CATEGORY[t] for t in tables}))}."
                       f" Rows collected more than {a[5]} days ago are past their data life"
                       " and still hidden.")


class _Rollback(Exception):
    pass


def run(purpose, principal_key, query_key, offered=None):
    handle, _ = (offered or PRINCIPALS)[principal_key]
    _title, tables, statement = QUERIES[query_key]
    artefacts, registered = consent_state(handle)
    current = next((a for a in artefacts if a[6]), artefacts[0])
    params = {"lineage": current[1], "artefact": current[0], "principal": current[9]}
    case, why = label(purpose, tables, artefacts, registered)
    shown = statement
    for name, value in params.items():
        shown = shown.replace(f"%({name})s", f"'{value}'")
    out = {"role": "adce_app", "purpose": purpose or "(none declared)", "sql": shown,
           "case": case, "why": why, "principal": handle, "write": query_key in WRITES}
    holder = {}
    try:
        if purpose:
            with purpose_session(config.app_dsn(), purpose) as conn:
                _execute(conn, statement, params, holder)
                raise _Rollback  # reads change nothing; writes are always undone
        else:
            # The session helper refuses to open a session without a purpose,
            # by design, so "no purpose" is a plain adce_app connection.
            with psycopg.connect(config.app_dsn()) as conn:
                _execute(conn, statement, params, holder)
                conn.rollback()
    except _Rollback:
        pass
    except (errors.InsufficientPrivilege, errors.CheckViolation) as exc:
        out.update(count=None, error=f"REFUSED. SQLSTATE {exc.sqlstate}: {exc.diag.message_primary}")
        out["agrees"] = case != "COVERED"
        return out
    out.update(holder)
    out["agrees"] = (out["count"] > 0) == (case == "COVERED") or (
        case == "COVERED" and principal_key in PAST_LIFE)
    return out


def _execute(conn, statement, params, holder):
    cur = conn.execute(statement, params)
    rows = cur.fetchall() if cur.description else []
    holder["columns"] = [d.name for d in cur.description] if cur.description else []
    holder["count"] = cur.rowcount if cur.rowcount >= 0 else len(rows)
    holder["rows"] = [[str(v) for v in r] for r in rows[:5]]
