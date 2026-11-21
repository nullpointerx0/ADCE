"""PRD section 9's reference scenario on one page: two applications, one database.

    python demo/ui/server.py          http://127.0.0.1:8765

A separate process on its own port, not a route on the ADCE API, which by
design returns no governed data (API.md section 5). Standard library only.

Every panel query runs as adce_app through adce.db.session, with the same
SQL and a different declared purpose. The one exception is the attack button
that shows the table owner is filtered too, which connects as adce_owner and
only reads. The scenario buttons run the command-line scripts in a separate
process, exactly as on the command line, including the superuser setup some
of those scripts do; the page itself holds no such connection. The live
panels (verifier, signed ingestion, withdrawal) also run in separate
processes: demo/live_*.py. Ingestion and withdrawal go to the running API
over HTTP, signed by this clone's test Consent Manager key, so consent state
changes only through the same route a Consent Manager uses. Nothing is
cached; every refresh is a new connection and new queries.

All data is synthetic.
"""

import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import psycopg
from psycopg import errors

from adce.db import config
from adce.db.session import purpose_session
from adce.seed.generate import FIXTURE_ACTIVE

PORT = 8765
PAGE = Path(__file__).with_name("index.html")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).parent))
import query

# The buttons run the command-line scripts, unchanged, in a separate process:
# the same commands `make demo` and `make demo-scenarios` run. Step 1 is left
# out: it drops and recreates the database under the page.
SCRIPTS = {f"step{n}": ["demo/demo.py", "--only", str(n)] for n in range(2, 10)}
SCRIPTS.update({f"scenario-{k}": ["demo/scenarios.py", "--only", k] for k in "abcdef"})


def run_script(name):
    proc = subprocess.run([sys.executable, "-u", *SCRIPTS[name]], cwd=ROOT, check=False,
                          capture_output=True, text=True, timeout=120)
    return {"command": "python -u " + " ".join(SCRIPTS[name]),
            "exit": proc.returncode, "output": proc.stdout + proc.stderr}


# Live panels (S5): each runs a demo/live_*.py script in a separate process and
# relays the JSON it prints. The verifier script holds the owner connection for
# a rolled-back transaction; the ingestion and withdrawal scripts go to the
# running API over HTTP, as a Consent Manager would.
from adce.verifier.mutate import COMPILER

MUTATIONS = {m.id: m.description for m in COMPILER}
INGEST_CASES = ["accept", "tamper", "wrong-key", "replay"]
RESULTS = sorted(ROOT.glob("docs/evidence/*_s4/*/summary.json"))
# E3 repeated on the large seed, as an additional data size (bench.run --dataset large).
RESULTS_LARGE = sorted(ROOT.glob("docs/evidence/*_e3_large/*/summary.json"))
# E2 under load and at several withdrawal rates (bench/e2_load.py).
RESULTS_LOAD = sorted(ROOT.glob("docs/evidence/*_e2_load/*/summary.json"))
# E3 arm 3, without the policy-supporting indexes (bench/e3_arm3.py).
RESULTS_ARM3 = sorted(ROOT.glob("docs/evidence/*/*-e3arm3/results.json"))
E1_MATRIX = sorted(ROOT.glob("docs/evidence/*_e1/matrix.json"))


def live(script, *args):
    proc = subprocess.run([sys.executable, "-u", f"demo/{script}", *args], cwd=ROOT, check=False,
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        return {"error": (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["failed"]}
    return json.loads(proc.stdout)


def results():
    if not RESULTS:
        return {"error": "no benchmark summary under docs/evidence/*_s4/"}
    data = json.loads(RESULTS[-1].read_text(encoding="utf-8"))
    data["path"] = str(RESULTS[-1].relative_to(ROOT)).replace("\\", "/")
    if RESULTS_LARGE:
        larger = json.loads(RESULTS_LARGE[-1].read_text(encoding="utf-8"))
        larger["path"] = str(RESULTS_LARGE[-1].relative_to(ROOT)).replace("\\", "/")
        data["larger"] = larger
    if RESULTS_LOAD:
        load = json.loads(RESULTS_LOAD[-1].read_text(encoding="utf-8"))
        load["path"] = str(RESULTS_LOAD[-1].relative_to(ROOT)).replace("\\", "/")
        data["load"] = load
    if RESULTS_ARM3:
        arm3 = json.loads(RESULTS_ARM3[-1].read_text(encoding="utf-8"))
        arm3["path"] = str(RESULTS_ARM3[-1].relative_to(ROOT)).replace("\\", "/")
        data["arm3"] = arm3
    return data


def e1():
    if not E1_MATRIX:
        return {"error": "no E1 matrix under docs/evidence/*_e1/; run make e1"}
    data = json.loads(E1_MATRIX[-1].read_text(encoding="utf-8"))
    data["path"] = str(E1_MATRIX[-1].relative_to(ROOT)).replace("\\", "/")
    return data


def options():
    return {"purposes": query.PURPOSES,
            "principals": {k: f"{h} ({d})" for k, (h, d) in query.principals().items()},
            "queries": {k: v[0] for k, v in query.QUERIES.items()},
            "scripts": list(SCRIPTS), "mutations": MUTATIONS, "ingest": INGEST_CASES}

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
        url = urlsplit(self.path)
        args = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        try:
            if url.path == "/api/options":
                self.send(200, json.dumps(options()), "application/json")
            elif url.path == "/api/query":
                offered = query.principals()
                if (args.get("purpose") not in query.PURPOSES
                        or args.get("principal") not in offered
                        or args.get("query") not in query.QUERIES):
                    self.send(400, json.dumps({"error": "not one of the offered choices"}),
                              "application/json")
                    return
                self.send(200, json.dumps(query.run(args["purpose"], args["principal"],
                                                    args["query"], offered)), "application/json")
            elif url.path == "/api/live/verifier" and args.get("m") in ("none", *MUTATIONS):
                self.send(200, json.dumps(live("live_verifier.py", args["m"])), "application/json")
            elif url.path == "/api/live/ingest" and args.get("case") in INGEST_CASES:
                self.send(200, json.dumps(live("live_ingest.py", args["case"])), "application/json")
            elif url.path == "/api/live/withdraw":
                extra = ["--large"] if args.get("source") == "large" else []
                self.send(200, json.dumps(live("live_withdraw.py", *extra)), "application/json")
            elif url.path == "/api/live/shred":
                self.send(200, json.dumps(live("live_shred.py")), "application/json")
            elif url.path == "/api/live/asof":
                self.send(200, json.dumps(live("live_asof.py")), "application/json")
            elif url.path == "/api/live/replay":
                if (not re.fullmatch(r"[0-9a-f-]{36}", args.get("lineage", "")) or not re.fullmatch(r"[0-9]{1,12}", args.get("at", ""))):
                    self.send(400, json.dumps({"error": "not a lineage id and an epoch second"}), "application/json")
                    return
                self.send(200, json.dumps(live("live_replay.py", args["lineage"], args["at"], "LOAN_ASSESSMENT", "BANK_TRANSACTIONS")),
                          "application/json")
            elif url.path == "/api/live/seal":
                self.send(200, json.dumps(live("live_seal.py")), "application/json")
            elif url.path == "/api/live/stale":
                self.send(200, json.dumps(live("live_stale.py")), "application/json")
            elif url.path == "/api/live/audit":
                self.send(200, json.dumps(live("live_audit.py")), "application/json")
            elif url.path == "/api/e1":
                self.send(200, json.dumps(e1()), "application/json")
            elif url.path == "/api/live/scale":
                self.send(200, json.dumps(live("live_scale.py")), "application/json")
            elif url.path == "/api/results":
                self.send(200, json.dumps(results()), "application/json")
            elif url.path.startswith("/api/run/") and url.path[9:] in SCRIPTS:
                self.send(200, json.dumps(run_script(url.path[9:])), "application/json")
            elif url.path == "/status":
                # The status page is the README's status table; served as plain text, locally.
                self.send(200, (ROOT / "README.md").read_text(encoding="utf-8"), "text/plain; charset=utf-8")
            elif url.path == "/":
                self.send(200, PAGE.read_text(encoding="utf-8"), "text/html; charset=utf-8")
            elif url.path == "/api/panels":
                self.send(200, json.dumps(panels()), "application/json")
            elif url.path.startswith("/api/attack/") and url.path[12:] in ATTACKS:
                self.send(200, json.dumps(ATTACKS[url.path[12:]]()), "application/json")
            else:
                self.send(404, "not found", "text/plain")
        except (psycopg.Error, OSError, ValueError, subprocess.TimeoutExpired) as exc:  # shown on the page, not hidden
            self.send(500, json.dumps({"error": f"{type(exc).__name__}: {exc}"}),
                      "application/json")

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    # http.server sets SO_REUSEADDR, and on Windows that lets a second server
    # bind a port another one already holds, so a stale instance can answer
    # silently. Without it, starting twice fails with "address in use".
    allow_reuse_address = False


def main():
    server = Server(("127.0.0.1", PORT), Handler)
    print(f"Synthetic data. http://127.0.0.1:{PORT}  (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
