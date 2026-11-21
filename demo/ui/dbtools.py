"""What the demo page reads from and does to the database, as fixed server-side code.

Three things live here, all local (the page server binds 127.0.0.1) and none of them takes SQL text
from the browser except the "Ask it yourself" box, which is the point of that box:

- ``live_state()``: the "Live database state" strip. Fixed queries only: rows per governed table,
  principals by consent state, audit entries, the chain's head and verification status, and the anchors'
  status, kept separate from the chain's. Row counts and consent state are read as the superuser,
  read-only, because the strip reports what is stored, not what a purpose may see.
- ``browse()``: the data browser. A table from an allowlist, columns from an allowlist, a page number.
  The same fixed, parameterised query runs twice: as the superuser (row security does not apply) and as
  ``adce_app`` with a purpose declared.
- ``run_sql()``: the "Ask it yourself" box. A visitor's statement runs as ``adce_demo``
  (migration 033) with the chosen purpose declared by ``SET LOCAL``, as exactly one statement, under a
  statement timeout, and by default inside a transaction that is rolled back.

``adce_demo`` cannot SET ROLE, call set_config, create objects or change the audit log. The superuser
connection in this module never receives text from the browser: table names and column lists come from
``TABLES`` below, values go in as bind parameters.
"""

import time
from datetime import UTC, datetime
from decimal import Decimal

import psycopg

from adce.audit import anchor, chain
from adce.db import config
from adce.db.session import PURPOSE_PATTERN, purpose_session, set_local_purpose

GOVERNED = ["app.customer", "app.account", "app.txn", "app.loan_application"]

# The browser's allowlist: table -> columns shown. Nothing outside it is ever selected. The encrypted
# column of app.customer and the Consent Managers' keys are left out on purpose.
TABLES = {
    "app.customer": ["customer_id", "principal_id", "full_name", "phone", "artefact_id", "collected_at"],
    "app.account": ["account_id", "customer_id", "account_type", "opened_on", "artefact_id", "collected_at"],
    "app.txn": ["txn_id", "account_id", "amount", "txn_time", "merchant_category", "artefact_id", "collected_at"],
    "app.loan_application": ["application_id", "customer_id", "amount_requested", "status", "artefact_id", "collected_at"],
    "consent.data_principal": ["principal_id", "cm_handle", "created_at"],
    "consent.consent_artefact": ["artefact_id", "principal_id", "status", "consent_start", "consent_expiry",
                                 "data_life_days", "supersedes_id", "ingested_at"],
    "consent.artefact_purpose": ["artefact_id", "purpose_code"],
    "consent.artefact_category": ["artefact_id", "category_code"],
    "consent.consent_event": ["event_id", "artefact_id", "event_type", "actor", "occurred_at"],
    "consent.erasure_task": ["task_id", "artefact_id", "status"],
}
PAGE_SIZE = 10
MAX_PAGE = 100000

# The principal's state is the state of the artefact nothing supersedes: WITHDRAWN, EXPIRED (by status or
# by the clock), or ACTIVE; NO_ARTEFACT for a principal row that has none (left by a removed artefact).
STATE_SQL = """
SELECT CASE WHEN a.artefact_id IS NULL THEN 'NO_ARTEFACT'
            WHEN a.status = 'WITHDRAWN' THEN 'WITHDRAWN'
            WHEN a.status = 'EXPIRED' OR a.consent_expiry < now() THEN 'EXPIRED'
            ELSE 'ACTIVE' END AS state, count(*)
FROM consent.data_principal p
LEFT JOIN LATERAL (
    SELECT x.* FROM consent.consent_artefact x
    WHERE x.principal_id = p.principal_id
      AND NOT EXISTS (SELECT 1 FROM consent.consent_artefact s WHERE s.supersedes_id = x.artefact_id)
    ORDER BY x.ingested_at DESC LIMIT 1) a ON true
GROUP BY 1
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _chain_status() -> dict:
    """The chain's own verdict (as adce_app, which may read the log) and, apart from it, the anchors'."""
    with psycopg.connect(config.app_dsn()) as conn:
        result = chain.verify(conn)
        anchored = anchor.verify_configured(conn)
    out = {"chainValid": result["valid"], "entriesChecked": result["entriesChecked"],
           "latestEventId": result.get("latestEventId"), "latestHash": result.get("latestHash")}
    if not result["valid"]:
        out["chainFailure"] = {k: result.get(k) for k in ("firstBadEventId", "reason")}
    if anchored.get("status") == "unavailable":
        out["anchors"] = {"status": "unavailable", "detail": anchored.get("detail")}
    else:
        out["anchors"] = {"status": "ok" if anchored["valid"] else "FAILED", "anchored": anchored.get("anchored"),
                          "count": anchored.get("anchorsChecked"), "lastAnchor": anchored.get("lastAnchor"),
                          "entriesAfterLastAnchor": anchored.get("entriesAfterLastAnchor")}
        if not anchored["valid"]:
            out["anchors"]["failure"] = anchored.get("failure")
            out["anchors"]["reason"] = anchored.get("reason")
    return out


def live_state() -> dict:
    with psycopg.connect(config.superuser_dsn()) as conn:
        conn.read_only = True
        rows = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in GOVERNED}
        states = dict(conn.execute(STATE_SQL).fetchall())
        events = conn.execute("SELECT count(*) FROM consent.consent_event").fetchone()[0]
        principals = conn.execute("SELECT count(*) FROM consent.data_principal").fetchone()[0]
        artefacts = conn.execute("SELECT count(*) FROM consent.consent_artefact").fetchone()[0]
    return {"read_at": _now(), "rows": rows,
            "principals": {"total": principals, "ACTIVE": states.get("ACTIVE", 0),
                           "WITHDRAWN": states.get("WITHDRAWN", 0), "EXPIRED": states.get("EXPIRED", 0),
                           "NO_ARTEFACT": states.get("NO_ARTEFACT", 0)},
            "artefacts": artefacts, "auditEntries": events, **_chain_status()}


# ------------------------------------------------------------------ data browser

def _cell(v):
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "(bytes)"
    if isinstance(v, Decimal):
        return str(v)
    return str(v)


def _page(conn, table: str, page: int) -> dict:
    columns = TABLES[table]
    # table and columns come from TABLES, never from the request; the page number is a bind parameter
    select = f"SELECT {', '.join(columns)} FROM {table} ORDER BY 1 LIMIT %s OFFSET %s"
    total = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    rows = conn.execute(select, (PAGE_SIZE, page * PAGE_SIZE)).fetchall()
    return {"total": total, "rows": [[_cell(v) for v in r] for r in rows]}


def browse(table: str, purpose: str, page: int) -> dict:
    if table not in TABLES:
        raise ValueError("not a table the browser offers")
    if purpose != "" and not PURPOSE_PATTERN.fullmatch(purpose):
        raise ValueError("not a purpose code")
    page = max(0, min(int(page), MAX_PAGE))
    with psycopg.connect(config.superuser_dsn()) as conn:
        conn.read_only = True
        superuser = _page(conn, table, page)
    if purpose:
        with purpose_session(config.app_dsn(), purpose) as conn:
            conn.execute("SET LOCAL statement_timeout = '15s'")
            role = conn.execute("SELECT current_user").fetchone()[0]
            app = _page(conn, table, page)
    else:
        with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '15s'")
            role = conn.execute("SELECT current_user").fetchone()[0]
            app = _page(conn, table, page)
    return {"table": table, "columns": TABLES[table], "page": page, "pageSize": PAGE_SIZE,
            "purpose": purpose or "(none declared)", "read_at": _now(),
            "superuser": {"role": "postgres (superuser; row security does not apply)", **superuser},
            "app": {"role": role, **app}}


# ------------------------------------------------------------------ Ask it yourself

MAX_SQL_CHARS = 4000
ROW_CAP = 50
TIMEOUT_MS = 10000


def _refusal(exc: psycopg.Error) -> dict:
    d = exc.diag
    out = {"sqlstate": exc.sqlstate, "message": d.message_primary or str(exc).splitlines()[0]}
    if d.message_detail:
        out["detail"] = d.message_detail
    if d.message_hint:
        out["hint"] = d.message_hint
    return out


def _outcome(error: dict | None, apply: bool, rows_affected: int | None, has_rows: bool) -> str:
    if error:
        if error["sqlstate"] == "42501" or "row-level security" in error["message"]:
            return "REFUSED"
        if error["sqlstate"] == "57014":
            return "TIMEOUT"
        return "ERROR"
    if has_rows:
        return "ROWS"
    return "APPLIED" if apply else "PREVIEW"


def run_sql(sql_text: str, purpose: str, apply: bool) -> dict:
    """One statement as ``adce_demo`` under ``purpose``. Rolled back unless ``apply`` is true.

    The statement is sent as a prepared statement, which the server accepts only as a single command
    (SQLSTATE 42601 for a second one); nothing here splits the text on semicolons. No parameters are
    passed, so a ``%`` in the text is the visitor's own.
    """
    text = (sql_text or "").strip()
    if not text:
        raise ValueError("type one SQL statement")
    if len(text) > MAX_SQL_CHARS:
        raise ValueError(f"the statement is longer than {MAX_SQL_CHARS} characters")
    if purpose != "" and not PURPOSE_PATTERN.fullmatch(purpose):
        raise ValueError("not a purpose code")
    out = {"sql": text, "purpose": purpose or "(none declared)", "mode": "applied" if apply else "preview, rolled back",
           "rowCap": ROW_CAP, "timeoutMs": TIMEOUT_MS}
    error, columns, rows, total, affected = None, [], [], None, None
    started = time.perf_counter()
    conn = psycopg.connect(config.demo_dsn(), autocommit=False)
    try:
        conn.execute(f"SET LOCAL statement_timeout = {TIMEOUT_MS}")
        conn.execute("SET LOCAL lock_timeout = 3000")
        conn.execute("SET LOCAL idle_in_transaction_session_timeout = 30000")
        if purpose:
            set_local_purpose(conn, purpose)
        out["role"] = conn.execute("SELECT current_user").fetchone()[0]
        try:
            with conn.cursor() as cur:
                cur.execute(text, prepare=True)
                if cur.description is not None:
                    columns = [c.name for c in cur.description]
                    total = 0
                    while True:
                        batch = cur.fetchmany(500)
                        if not batch:
                            break
                        total += len(batch)
                        if len(rows) < ROW_CAP:
                            rows.extend([_cell(v) for v in r] for r in batch[: ROW_CAP - len(rows)])
                    affected = cur.rowcount if cur.rowcount >= 0 else total
                else:
                    affected = cur.rowcount if cur.rowcount >= 0 else None
            if apply:
                conn.commit()
            else:
                conn.rollback()
        except psycopg.Error as exc:
            error = _refusal(exc)
            conn.rollback()
    finally:
        conn.close()
    out.update(error=error, columns=columns, rows=rows, totalRows=total, rowsAffected=affected,
               truncated=bool(total and total > ROW_CAP), elapsedMs=round((time.perf_counter() - started) * 1000),
               ran_at=_now())
    out["badge"] = _outcome(error, apply, affected, bool(columns))
    return out


# ------------------------------------------------------------------ example statements for the box

def examples() -> list[dict]:
    """Chips for the box. The insert names the fixture person's own account and lineage, read from the
    consent schema and the governed tables as ``adce_app`` under the purpose that may see them."""
    from adce.seed.generate import FIXTURE_ACTIVE

    with psycopg.connect(config.app_dsn()) as conn:
        lineage = conn.execute(
            "SELECT a.lineage_id FROM consent.consent_artefact a JOIN consent.data_principal p USING (principal_id)"
            " WHERE p.cm_handle = %s AND a.supersedes_id IS NULL", (FIXTURE_ACTIVE,)).fetchone()[0]
    with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
        account = conn.execute("SELECT min(account_id) FROM app.account WHERE lineage_id = %s", (lineage,)).fetchone()[0]
    insert = ("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)\n"
              f"VALUES ({account}, 999.00, now(), 'TRAVEL', '{lineage}', '{lineage}')")
    return [
        {"id": "read", "label": "Read five rows", "purpose": "LOAN_ASSESSMENT",
         "sql": "SELECT txn_id, amount, merchant_category FROM app.txn ORDER BY txn_id LIMIT 5"},
        {"id": "read-none", "label": "Read with no purpose", "purpose": "",
         "sql": "SELECT count(*) FROM app.txn"},
        {"id": "insert-refused", "label": "Insert under the wrong purpose", "purpose": "CROSS_SELL", "sql": insert},
        {"id": "insert-ok", "label": "Insert under the right purpose", "purpose": "LOAN_ASSESSMENT", "sql": insert},
        {"id": "delete-visible", "label": "Delete a row the purpose can see", "purpose": "LOAN_ASSESSMENT",
         "sql": "DELETE FROM app.txn WHERE txn_id = (SELECT min(txn_id) FROM app.txn)"},
        {"id": "delete-hidden", "label": "Delete with no purpose", "purpose": "",
         "sql": "DELETE FROM app.txn WHERE txn_id = (SELECT min(txn_id) FROM app.txn)"},
        {"id": "join", "label": "Join three tables", "purpose": "LOAN_ASSESSMENT",
         "sql": ("SELECT c.full_name, count(*) AS txns\nFROM app.customer c\n"
                 "JOIN app.account a ON a.customer_id = c.customer_id\n"
                 "JOIN app.txn t ON t.account_id = a.account_id\nGROUP BY c.full_name ORDER BY txns DESC LIMIT 5")},
        {"id": "two", "label": "Two statements", "purpose": "LOAN_ASSESSMENT", "sql": "SELECT 1; SELECT 2"},
        {"id": "set-role", "label": "Switch role", "purpose": "LOAN_ASSESSMENT", "sql": "SET ROLE adce_owner"},
    ]


# ------------------------------------------------------------------ the chain, live

def live_chain(n: int = 5) -> dict:
    """The last ``n`` entries of the audit chain as ``adce_app`` reads them, and whether the whole chain verifies."""
    with psycopg.connect(config.app_dsn()) as conn:
        rows = conn.execute(chain.ENTRIES).fetchall()
    result = chain.verify_rows(rows)
    by_prev = {r[1]: r for r in rows}
    ordered, expected = [], chain.GENESIS
    while expected in by_prev:
        row = by_prev.pop(expected)
        ordered.append(row)
        expected = row[2]
    shown = ordered[-n:]
    first = len(ordered) - len(shown)
    blocks = [{"position": first + i + 1, "event_id": r[0], "event_type": r[4], "prev_hash": r[1], "hash": r[2]}
              for i, r in enumerate(shown)]
    return {"read_at": _now(), "valid": result["valid"], "entries": result["entriesChecked"], "blocks": blocks,
            "failure": None if result["valid"] else {k: result.get(k) for k in ("firstBadEventId", "reason")}}
