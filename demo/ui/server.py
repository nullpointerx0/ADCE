# Flow: connects the demo page to ingestion, enforcement, withdrawal and audit examples.
# Reads: PostgreSQL state, recorded evidence files and outputs from live scripts.
# Writes: some routes or scripts change synthetic database data; others only read.
# Security: Host and Origin allowlists guard requests, but state-changing GET routes remain.
# Demo: the page server serves all panels, including Ask it yourself.
"""PRD section 9's reference scenario on one page: two applications, one database.

    python demo/ui/server.py          http://127.0.0.1:8765

A separate process on its own port, not a route on the ADCE API, which by
design returns no governed data (API.md section 5). Standard library only.

Every panel query runs as adce_app through adce.db.session, with the same
SQL and a different declared purpose. The one exception is the attack button
that shows the table owner is filtered too, which connects as adce_owner and
only reads. The scenario buttons run the command-line scripts in a separate
process, exactly as on the command line, including the superuser setup some
of those scripts do. The page server itself holds two kinds of connection beyond adce_app, both
from fixed code in dbtools.py: a read-only superuser connection for the live state strip and the
data browser (fixed queries over an allowlist, nothing typed by the browser), and adce_demo for the
"Ask it yourself" box (one statement, rolled back unless applied). The routes refuse a Host or
Origin that is not this server's own address. The live
panels (verifier, signed ingestion, withdrawal) also run in separate
processes: demo/panels/live_*.py. Ingestion and withdrawal go to the running API
over HTTP, signed by this clone's test Consent Manager key, so consent state
changes only through the same route a Consent Manager uses. Nothing is
cached; every refresh is a new connection and new queries.

All data is synthetic.
"""

import json
import os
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
FONTS = Path(__file__).with_name("fonts")
FONT_FILES = {"atkinson-hyperlegible-latin-400-normal.woff2", "atkinson-hyperlegible-latin-700-normal.woff2"}


def parse_allowlist(value):
    """A comma-separated opt-in list. Exact entries only: a wildcard is refused, so no setting can open the checks wide.

    Take comma-separated values and return normalized exact entries. Raise SystemExit if any
    entry contains a wildcard. It does not access a database."""
    items = {v.strip().lower() for v in (value or "").split(",") if v.strip()}
    wild = sorted(v for v in items if "*" in v)
    if wild:
        raise SystemExit(f"server: wildcards are not allowed in ADCE_ALLOWED_HOSTS or ADCE_ALLOWED_ORIGINS: {wild}")
    return items


# By default only this machine's own address is answered. Behind a proxy (docs/guides/CADDY.md) the proxy's address can be allowed
# with ADCE_ALLOWED_HOSTS (host:port, as it appears in the Host header) and ADCE_ALLOWED_ORIGINS (scheme://host[:port], as
# the browser sends it). Both are unset unless someone sets them, and both are exact matches.
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"} | parse_allowlist(os.environ.get("ADCE_ALLOWED_HOSTS"))
ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"} | {
    o.rstrip("/") for o in parse_allowlist(os.environ.get("ADCE_ALLOWED_ORIGINS"))}
# The address the server listens on. 127.0.0.1 on the host; in the container stack it is 0.0.0.0 inside the container,
# whose published port is bound to 127.0.0.1 on the host by docker/compose.demo.yml.
BIND = os.environ.get("ADCE_DEMO_BIND", "127.0.0.1")
# Set by the container stack: no scripted step there may need the Docker socket, `make` or the host's files.
CONTAINER_MODE = os.environ.get("ADCE_CONTAINER_MODE") == "1"
MAX_BODY = 20000
PAGE = Path(__file__).with_name("index.html")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).parent))
import dbtools
import query

# The buttons run the command-line scripts, unchanged, in a separate process:
# the same commands `make demo` and `make demo-scenarios` run. Step 1 is left
# out: it drops and recreates the database under the page.
SCRIPTS = {f"step{n}": ["demo/demo.py", "--only", str(n)] for n in range(2, 10)}
SCRIPTS.update({f"scenario-{k}": ["demo/scenarios.py", "--only", k] for k in "abcdef"})


def run_script(name):
    """Take an allowed script name and run that demo command in a subprocess. Return command, exit code
    and output; the selected script may change synthetic database state."""
    proc = subprocess.run([sys.executable, "-u", *SCRIPTS[name]], cwd=ROOT, check=False,
                          capture_output=True, text=True, timeout=120)
    return {"command": "python -u " + " ".join(SCRIPTS[name]),
            "exit": proc.returncode, "output": proc.stdout + proc.stderr}


RESET = [[sys.executable, "-u", "-m", "adce.seed.generate", "--seed", os.environ.get("SEED", "20261005")]]


def reset_demo_data():
    """The same command as make seed: the default seed, replacing what the page changed.

    Run the configured seed command and return its exit status and output. This replaces demo
    data in the database and should only be used intentionally."""
    outputs = []
    for command in RESET:
        proc = subprocess.run(command, cwd=ROOT, check=False, capture_output=True, text=True, timeout=900)
        outputs.append({"command": " ".join(command[1:]), "exit": proc.returncode,
                        "output": (proc.stdout + proc.stderr)[-2000:]})
        if proc.returncode:
            break
    return {"exit": outputs[-1]["exit"], "steps": outputs}


# Live panels (S5): each runs a demo/panels/live_*.py script in a separate process and
# relays the JSON it prints. The verifier script holds the owner connection for
# a rolled-back transaction; the ingestion and withdrawal scripts go to the
# running API over HTTP, as a Consent Manager would.
from adce.verifier.mutate import COMPILER

MUTATIONS = {m.id: m.description for m in COMPILER}
INGEST_CASES = ["accept", "tamper", "wrong-key", "replay"]
RESULTS = sorted(ROOT.glob("bench/evidence/*_e2-e3-withdrawal-and-overhead/*/summary.json"))
# E3 repeated on the large seed, as an additional data size (bench.run --dataset large).
RESULTS_LARGE = sorted(ROOT.glob("bench/evidence/*_e3-overhead-large-data/*/summary.json"))
# E2 under load and at several withdrawal rates (bench/e2_load.py).
RESULTS_LOAD = sorted(ROOT.glob("bench/evidence/*_e2-withdrawal-under-load/*/summary.json"))
# E3 arm 3, without the policy-supporting indexes (bench/e3_arm3.py).
RESULTS_ARM3 = sorted(ROOT.glob("bench/evidence/*/*-e3arm3/results.json"))
E1_MATRIX = sorted(ROOT.glob("bench/evidence/*_e1-attack-matrix/matrix.json"))


def live(script, *args):
    """Take a live script name and arguments, run it in a subprocess and return its JSON result or an
    error dictionary. The selected script may read or change synthetic data."""
    proc = subprocess.run([sys.executable, "-u", f"demo/panels/{script}", *args], cwd=ROOT, check=False,
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        return {"error": (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["failed"]}
    return json.loads(proc.stdout)


def results():
    """Read recorded benchmark summary files and return their results or an error dictionary. It reads
    files, not live PostgreSQL or MongoDB data."""
    if not RESULTS:
        return {"error": "no benchmark summary under bench/evidence/*_e2-e3-withdrawal-and-overhead/"}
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
    """Read the recorded E1 matrix file and return it with its path, or an error dictionary if absent.
    It does not access a database."""
    if not E1_MATRIX:
        return {"error": "no E1 matrix under bench/evidence/*_e1-attack-matrix/; run make e1"}
    data = json.loads(E1_MATRIX[-1].read_text(encoding="utf-8"))
    data["path"] = str(E1_MATRIX[-1].relative_to(ROOT)).replace("\\", "/")
    return data


# Supply the page with the permitted purpose and demo choices.
def options():
    """Read offered principals and return available purposes, queries, scripts and panel choices. It
    reads database-backed principal choices but does not change data."""
    return {"purposes": query.PURPOSES,
            "principals": {k: f"{h} ({d})" for k, (h, d) in query.principals().items()},
            "queries": {k: v[0] for k, v in query.QUERIES.items()},
            "scripts": list(SCRIPTS), "container": CONTAINER_MODE, "mutations": MUTATIONS, "ingest": INGEST_CASES,
            "tables": list(dbtools.TABLES), "examples": dbtools.examples()}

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
    """Read the fixture principal and its first artefact from PostgreSQL and return its lineage ID. It
    does not write data; database errors can propagate."""
    with psycopg.connect(config.app_dsn()) as conn:
        return conn.execute(
            "SELECT a.lineage_id FROM consent.consent_artefact a"
            " JOIN consent.data_principal p USING (principal_id)"
            " WHERE p.cm_handle = %s AND a.supersedes_id IS NULL",
            (FIXTURE_ACTIVE,)).fetchone()[0]


# Run the same query under different purposes to show how row security changes the answer.
def panels():
    """Read the fixture lineage and run the same query with two purposes. Return role, purpose, counts
    and sample rows for the two cards. The queries read PostgreSQL and write nothing."""
    lineage = lineage_of_principal()
    out = {"principal": FIXTURE_ACTIVE, "lineage": str(lineage),
           "at": datetime.now(UTC).isoformat(timespec="seconds"), "panels": {}}
    for key, (title, purpose) in APPS.items():
        # purpose_session uses SET LOCAL, so this purpose ends with the transaction.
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
# The runtime role cannot execute set_config inside this query; migration 011 checks that restriction.
TOGGLE = """SELECT count(*) FROM app.txn
WHERE set_config('app.purpose',
        CASE current_setting('app.purpose') WHEN 'LOAN_ASSESSMENT' THEN 'CROSS_SELL'
             ELSE 'LOAN_ASSESSMENT' END, true) IS NOT NULL"""


def refused(exc):
    """Take a PostgreSQL exception and return a displayable refusal with its SQLSTATE. It does not
    access a database."""
    return {"result": f"REFUSED. SQLSTATE {exc.sqlstate}: {exc.diag.message_primary}"}


def counted(conn):
    """Take a connection, count visible transaction rows and return display text. It reads PostgreSQL
    but does not write rows."""
    return {"result": f"{conn.execute(COUNT).fetchone()[0]} rows, no error"}


def attack_no_purpose():
    """Query transaction visibility as the app role with no purpose and return the display result. It
    reads PostgreSQL and changes no rows."""
    with psycopg.connect(config.app_dsn()) as conn:
        return {"role": "adce_app", "purpose": "(none declared)", "sql": COUNT, **counted(conn)}


def attack_unknown_purpose():
    """Query as the app with an unregistered purpose and return the display result. It reads PostgreSQL
    and changes no rows."""
    with purpose_session(config.app_dsn(), "NOT_A_REGISTERED_PURPOSE") as conn:
        return {"role": "adce_app", "purpose": "NOT_A_REGISTERED_PURPOSE", "sql": COUNT,
                **counted(conn)}


def attack_owner():
    # The one connection that is not adce_app: read-only, to show FORCE.
    """Count rows as the table owner without a purpose and return the result. The read demonstrates
    forced row security; it does not change rows."""
    with psycopg.connect(config.owner_dsn()) as conn:
        return {"role": "adce_owner (owns app.txn)", "purpose": "(none)", "sql": COUNT,
                **counted(conn)}


def attack_insert():
    """Try an insert under a purpose that does not cover the fixture lineage and return the outcome. An
    unexpected successful insert is rolled back; the test protects against unauthorized writes."""
    lineage = lineage_of_principal()
    with purpose_session(config.app_dsn(), "LOAN_ASSESSMENT") as conn:
        account = conn.execute("SELECT min(account_id) FROM app.account WHERE lineage_id = %s",
                               (lineage,)).fetchone()[0]
    # The artefact and lineage are a composite reference, not independent evidence identifiers.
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
    """Internal exception used to roll back an unexpected successful attack insert. Raising it does not
    by itself change database data."""
    pass  # noqa: PIE790 -- keep the original class body.


def attack_toggle():
    """Attempt to change purpose inside a query and return whether it was refused. It reads PostgreSQL
    and demonstrates the set_config restriction."""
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
    """Handles HTTP requests from the demo page. Its routes can read or change synthetic data; Host and
    Origin checks limit accepted requests."""
    def send(self, status, body, content_type):
        """Take a status, text body and content type and send an HTTP response. It does not access a
        database."""
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_font(self, name):
        """Take an allowed font filename and send its bytes. It reads a local file, not PostgreSQL or
        MongoDB."""
        data = (FONTS / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "font/woff2")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    # Reject unexpected Host and Origin headers before processing a request.
    def local_only(self):
        """Refuse a request whose Host or supplied Origin is not on the allowlist.

        Check the request Host and optional Origin against the allowlists. Return True or send
        403 and return False. This does not block cross-site requests that have no Origin."""
        if (self.headers.get("Host") or "").lower() not in HOSTS:
            self.send(403, json.dumps({"error": "this server answers only on 127.0.0.1"}), "application/json")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin.rstrip("/").lower() not in ORIGINS:
            self.send(403, json.dumps({"error": "cross-site request refused"}), "application/json")
            return False
        return True

    def do_POST(self):
        """Handle the SQL and reset POST routes, which expect JSON.

        Read a JSON request for SQL or reset and send the result. Depending on the operation
        it can change PostgreSQL or reset demo data. Invalid requests receive an HTTP error."""
        if not self.local_only():
            return
        url = urlsplit(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                # Read (and drop) a bounded amount first: answering and closing while the client is still
                # sending makes some clients see a connection reset instead of the 413.
                self.rfile.read(min(length, 1_000_000))
                self.send(413, json.dumps({"error": "request body too large"}), "application/json")
                return
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                self.send(415, json.dumps({"error": "send application/json"}), "application/json")
                return
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise TypeError("the body is not a JSON object")
            if url.path == "/api/sql":
                self.send(200, json.dumps(dbtools.run_sql(body.get("sql", ""), body.get("purpose", ""),
                                                          body.get("apply") is True)), "application/json")
            elif url.path == "/api/reset":
                if body.get("confirm") is not True:
                    self.send(400, json.dumps({"error": "confirmation missing"}), "application/json")
                    return
                self.send(200, json.dumps(reset_demo_data()), "application/json")
            else:
                self.send(404, json.dumps({"error": "not found"}), "application/json")
        except (ValueError, TypeError) as exc:
            self.send(400, json.dumps({"error": str(exc)}), "application/json")
        except (psycopg.Error, OSError, subprocess.TimeoutExpired) as exc:
            self.send(500, json.dumps({"error": f"{type(exc).__name__}: {exc}"}), "application/json")

    def do_GET(self):
        """Dispatch a page, data or live-demo request and send the result. Some live GET routes change
        data; it is not safe to treat every GET as read-only."""
        if not self.local_only():
            return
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
            elif url.path.startswith("/fonts/") and url.path[7:] in FONT_FILES:
                self.send_font(url.path[7:])
            elif url.path == "/api/chain":
                self.send(200, json.dumps(dbtools.live_chain()), "application/json")
            elif url.path == "/api/state":
                self.send(200, json.dumps(dbtools.live_state()), "application/json")
            elif url.path == "/api/browse":
                page = args.get("page", "0")
                if not page.isdigit() or len(page) > 6:
                    self.send(400, json.dumps({"error": "page is not a number"}), "application/json")
                    return
                self.send(200, json.dumps(dbtools.browse(args.get("table", ""), args.get("purpose", ""), int(page))),
                          "application/json")
            elif url.path == "/api/e1":
                self.send(200, json.dumps(e1()), "application/json")
            elif url.path == "/api/live/scale":
                self.send(200, json.dumps(live("live_scale.py")), "application/json")
            elif url.path == "/api/results":
                self.send(200, json.dumps(results()), "application/json")
            elif url.path.startswith("/api/run/") and url.path[9:] in SCRIPTS:
                self.send(200, json.dumps(run_script(url.path[9:])), "application/json")
            elif url.path == "/status":
                # The status page is docs/STATUS.md; served as plain text, locally.
                self.send(200, (ROOT / "docs" / "STATUS.md").read_text(encoding="utf-8"), "text/plain; charset=utf-8")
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
        """Suppress the default HTTP request log. It returns None and does not access a database."""
        pass  # noqa: PIE790 -- keep the original method body.


class Server(ThreadingHTTPServer):
    # http.server sets SO_REUSEADDR, and on Windows that lets a second server
    # bind a port another one already holds, so a stale instance can answer
    # silently. Without it, starting twice fails with "address in use".
    """Threaded HTTP server with address reuse disabled. Its handler decides which requests read or
    change data."""
    allow_reuse_address = False


def main():
    """Start the page server on the configured bind address and port. Serve until interrupted and close
    the server; individual requests may change synthetic data."""
    server = Server((BIND, PORT), Handler)
    print(f"Synthetic data. http://127.0.0.1:{PORT}  (listening on {BIND}; Ctrl-C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
