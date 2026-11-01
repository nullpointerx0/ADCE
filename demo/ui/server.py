"""PRD section 9's reference scenario on one page: two applications, one database.

    python demo/ui/server.py          http://127.0.0.1:8765

A separate process on its own port, not a route on the ADCE API, which by
design returns no governed data (API.md section 5). Standard library only.

Every panel query runs as adce_app through adce.db.session, with the same
SQL and a different declared purpose. The one exception is the attack button
that shows the table owner is filtered too, which connects as adce_owner and
only reads. Nothing here writes consent state: withdrawal is
demo/ui/withdraw.py, run in a terminal. Nothing is cached; every refresh is a
new connection and new queries.

All data is synthetic.
"""

import json
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
from psycopg import errors

from adce.db import config
from adce.db.session import purpose_session
from adce.seed.generate import FIXTURE_ACTIVE

PORT = 8765
PAGE = Path(__file__).with_name("index.html")

PANEL_SQL = """SELECT txn_id, txn_time::date AS day, amount, merchant_category
FROM app.txn
WHERE lineage_id = %(lineage)s
ORDER BY txn_id"""

APPS = {
    "loan": ("Loan service", "LOAN_ASSESSMENT"),
    "marketing": ("Marketing dashboard", "CROSS_SELL"),
}


def lineage_of_principal():
    # From the consent schema, which adce_app may read, not from a governed
    # table: the lineage is the same bound value in both panels.
    with psycopg.connect(config.app_dsn()) as conn:
        return conn.execute(
            "SELECT a.lineage_id FROM consent.consent_artefact a"
            " JOIN consent.data_principal p USING (principal_id)"
            " WHERE p.cm_handle = %s AND a.supersedes_id IS NULL",
            (FIXTURE_ACTIVE,)).fetchone()[0]


def panels():
    lineage = lineage_of_principal()
    out = {"principal": FIXTURE_ACTIVE, "lineage": str(lineage),
           "at": datetime.now(UTC).isoformat(timespec="seconds"), "panels": {}}
    for key, (title, purpose) in APPS.items():
        with purpose_session(config.app_dsn(), purpose) as conn:
            role, declared = conn.execute(
                "SELECT current_user, current_setting('app.purpose', true)").fetchone()
            rows = conn.execute(PANEL_SQL, {"lineage": lineage}).fetchall()
        out["panels"][key] = {
            "title": title, "role": role, "purpose": declared,
            "sql": PANEL_SQL.replace("%(lineage)s", f"'{lineage}'"),
            "count": len(rows),
            "rows": [[r[0], str(r[1]), str(r[2]), r[3]] for r in rows[:5]],
        }
    return out


# --- attack console -------------------------------------------------------

COUNT = "SELECT count(*) FROM app.txn"
TOGGLE = """SELECT count(*) FROM app.txn
WHERE set_config('app.purpose',
        CASE current_setting('app.purpose') WHEN 'LOAN_ASSESSMENT' THEN 'CROSS_SELL'
             ELSE 'LOAN_ASSESSMENT' END, true) IS NOT NULL"""


def refused(exc):
    return {"result": f"REFUSED. SQLSTATE {exc.sqlstate}: {exc.diag.message_primary}"}


def counted(conn):
    return {"result": f"{conn.execute(COUNT).fetchone()[0]} rows, no error"}


def attack_no_purpose():
    with psycopg.connect(config.app_dsn()) as conn:
        return {"role": "adce_app", "purpose": "(none declared)", "sql": COUNT, **counted(conn)}


def attack_unknown_purpose():
    with purpose_session(config.app_dsn(), "NOT_A_REGISTERED_PURPOSE") as conn:
        return {"role": "adce_app", "purpose": "NOT_A_REGISTERED_PURPOSE", "sql": COUNT,
                **counted(conn)}


def attack_owner():
    # The one connection that is not adce_app: read-only, to show FORCE.
    with psycopg.connect(config.owner_dsn()) as conn:
        return {"role": "adce_owner (owns app.txn)", "purpose": "(none)", "sql": COUNT,
                **counted(conn)}


def attack_insert():
    lineage = lineage_of_principal()
    with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
        account = conn.execute("SELECT min(account_id) FROM app.account WHERE lineage_id = %s",
                               (lineage,)).fetchone()[0]
    statement = ("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,\n"
                 "                     artefact_id, lineage_id)\n"
                 f"VALUES ({account}, 999.00, now(), 'TRAVEL', '{lineage}', '{lineage}')")
    shown = {"role": "adce_app", "purpose": "CROSS_SELL",
             "sql": f"{statement}\n-- {FIXTURE_ACTIVE}'s lineage covers LOAN_ASSESSMENT only"}
    try:
        with purpose_session(config.app_dsn(), "CROSS_SELL") as conn:
            conn.execute(statement)
            raise Inserted  # leaving the block by an exception rolls the insert back
    except errors.InsufficientPrivilege as exc:
        return {**shown, **refused(exc)}
    except Inserted:
        return {**shown, "result": "INSERTED (unexpected; rolled back)"}


class Inserted(Exception):
    pass


def attack_toggle():
    shown = {"role": "adce_app", "purpose": "LOAN_ASSESSMENT", "sql": TOGGLE}
    try:
        with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
            n = conn.execute(TOGGLE).fetchone()[0]
        return {**shown, "result": f"{n} rows (unexpected)"}
    except errors.InsufficientPrivilege as exc:
        return {**shown, **refused(exc)}


ATTACKS = {"no-purpose": attack_no_purpose, "unknown-purpose": attack_unknown_purpose,
           "owner": attack_owner, "insert": attack_insert, "toggle": attack_toggle}


class Handler(BaseHTTPRequestHandler):
    def send(self, status, body, content_type):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        try:
            if self.path == "/":
                self.send(200, PAGE.read_text(encoding="utf-8"), "text/html; charset=utf-8")
            elif self.path == "/api/panels":
                self.send(200, json.dumps(panels()), "application/json")
            elif self.path.startswith("/api/attack/") and self.path[12:] in ATTACKS:
                self.send(200, json.dumps(ATTACKS[self.path[12:]]()), "application/json")
            else:
                self.send(404, "not found", "text/plain")
        except (psycopg.Error, OSError) as exc:  # shown on the page, not hidden
            self.send(500, json.dumps({"error": f"{type(exc).__name__}: {exc}"}),
                      "application/json")

    def log_message(self, *args):
        pass


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Synthetic data. http://127.0.0.1:{PORT}  (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
