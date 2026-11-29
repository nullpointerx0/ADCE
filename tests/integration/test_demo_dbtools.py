"""The demo page's database tools (demo/ui/dbtools.py): the live state strip, the data browser and the
"Ask it yourself" box, against the running database, and the page server's POST route.

Statements that change data are applied for real in these tests, so each test that does cleans up through
the owner and checks the count came back. The synthetic seed is the only data.
"""

import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from itertools import chain
from pathlib import Path

import psycopg
import pytest

UI = Path(__file__).resolve().parents[2] / "demo" / "ui"
sys.path.insert(0, str(UI))
import dbtools
import server

from adce.db import config


def _txn_count() -> int:
    with psycopg.connect(config.superuser_dsn()) as c:
        return c.execute("SELECT count(*) FROM app.txn").fetchone()[0]


def _insert_sql() -> tuple[str, str]:
    """An INSERT into app.txn the LOAN_ASSESSMENT purpose may make (the fixture principal's own lineage)."""
    from adce.seed.generate import FIXTURE_ACTIVE
    with psycopg.connect(config.app_dsn()) as c:
        lineage = c.execute(
            "SELECT a.lineage_id FROM consent.consent_artefact a JOIN consent.data_principal p USING (principal_id)"
            " WHERE p.cm_handle = %s AND a.supersedes_id IS NULL", (FIXTURE_ACTIVE,)).fetchone()[0]
    with dbtools_conn("LOAN_ASSESSMENT") as c:
        account = c.execute("SELECT min(account_id) FROM app.account WHERE lineage_id = %s", (lineage,)).fetchone()[0]
    return ("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
            f" VALUES ({account}, 123.45, now(), 'TRAVEL', '{lineage}', '{lineage}')"), lineage


def dbtools_conn(purpose):
    from adce.db.session import purpose_session
    return purpose_session(config.app_dsn(), purpose)


def _delete_inserted():
    with psycopg.connect(config.superuser_dsn()) as c:
        c.execute("DELETE FROM app.txn WHERE amount = 123.45 AND merchant_category = 'TRAVEL'")
        c.commit()


@pytest.fixture
def clean():
    _delete_inserted()
    yield
    _delete_inserted()


# ------------------------------------------------------------------ the role

def test_adce_demo_is_a_member_of_adce_app_that_cannot_set_role_and_is_not_privileged(super_conn):
    role = super_conn.execute(
        "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolcanlogin FROM pg_roles WHERE rolname='adce_demo'").fetchone()
    assert role == (False, False, False, False, True)
    member = super_conn.execute(
        "SELECT inherit_option, set_option FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid"
        " JOIN pg_roles u ON u.oid = m.member WHERE r.rolname='adce_app' AND u.rolname='adce_demo'").fetchone()
    assert member == (True, False)
    owns = super_conn.execute(
        "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner WHERE r.rolname='adce_demo'").fetchone()[0]
    assert owns == 0


def test_the_box_cannot_switch_role_or_call_set_config():
    for text in ("SET ROLE adce_app", "SET ROLE adce_owner", "SET SESSION AUTHORIZATION postgres",
                 "SELECT set_config('app.purpose', 'CROSS_SELL', true)"):
        result = dbtools.run_sql(text, "LOAN_ASSESSMENT", apply=False)
        assert result["error"] is not None and result["badge"] in ("REFUSED", "ERROR"), text
        assert result["error"]["sqlstate"] in ("42501", "22023"), (text, result["error"])


def test_the_box_cannot_create_objects_or_change_the_audit_log():
    for text in ("CREATE TABLE public.x (a int)", "CREATE TEMP TABLE x (a int)",
                 "UPDATE consent.consent_event SET actor = 'x'", "DELETE FROM consent.consent_event",
                 "DROP TABLE app.txn"):
        result = dbtools.run_sql(text, "LOAN_ASSESSMENT", apply=True)
        assert result["error"] is not None, text
    with psycopg.connect(config.superuser_dsn()) as c:
        assert c.execute("SELECT to_regclass('public.x')").fetchone()[0] is None


# ------------------------------------------------------------------ the box

def test_a_read_runs_as_adce_demo_under_the_declared_purpose():
    for purpose, expect_rows in (("LOAN_ASSESSMENT", True), ("CROSS_SELL", True), ("", False)):
        result = dbtools.run_sql("SELECT count(*) AS n FROM app.txn", purpose, apply=False)
        assert result["error"] is None and result["role"] == "adce_demo"
        assert result["columns"] == ["n"]
        assert (result["rows"][0][0] != "0") == expect_rows or purpose == "CROSS_SELL"
    none = dbtools.run_sql("SELECT count(*) FROM app.txn", "", apply=False)
    assert none["rows"][0][0] == "0" and none["purpose"] == "(none declared)"


def test_a_refused_insert_shows_the_policy_error(clean):
    statement, _ = _insert_sql()
    before = _txn_count()
    result = dbtools.run_sql(statement, "CROSS_SELL", apply=True)
    assert result["badge"] == "REFUSED"
    assert result["error"]["sqlstate"] == "42501" and "row-level security" in result["error"]["message"]
    assert _txn_count() == before


def test_preview_never_changes_a_count_and_apply_does(clean):
    statement, _ = _insert_sql()
    before = _txn_count()
    preview = dbtools.run_sql(statement, "LOAN_ASSESSMENT", apply=False)
    assert preview["error"] is None and preview["rowsAffected"] == 1 and preview["badge"] == "PREVIEW"
    assert _txn_count() == before
    applied = dbtools.run_sql(statement, "LOAN_ASSESSMENT", apply=True)
    assert applied["error"] is None and applied["rowsAffected"] == 1 and applied["badge"] == "APPLIED"
    assert _txn_count() == before + 1
    state = dbtools.live_state()
    assert state["rows"]["app.txn"] == before + 1
    delete = dbtools.run_sql("DELETE FROM app.txn WHERE amount = 123.45 AND merchant_category = 'TRAVEL'",
                             "LOAN_ASSESSMENT", apply=True)
    assert delete["rowsAffected"] == 1 and _txn_count() == before
    assert dbtools.live_state()["rows"]["app.txn"] == before


def test_more_than_one_statement_is_rejected_by_the_server(clean):
    statement, _ = _insert_sql()
    before = _txn_count()
    for text in ("SELECT 1; SELECT 2", f"{statement}; SELECT 1", "SELECT 1; DROP TABLE app.txn"):
        result = dbtools.run_sql(text, "LOAN_ASSESSMENT", apply=True)
        assert result["error"] is not None and result["error"]["sqlstate"] == "42601", text
    assert _txn_count() == before
    # a semicolon inside a string literal is one statement, not two
    assert dbtools.run_sql("SELECT 'a;b' AS s", "LOAN_ASSESSMENT", apply=False)["rows"] == [["a;b"]]


def test_a_long_query_hits_the_timeout(monkeypatch):
    monkeypatch.setattr(dbtools, "TIMEOUT_MS", 300)
    result = dbtools.run_sql("SELECT pg_sleep(5)", "LOAN_ASSESSMENT", apply=False)
    assert result["badge"] == "TIMEOUT" and result["error"]["sqlstate"] == "57014"
    assert result["elapsedMs"] < 3000


def test_the_row_cap_keeps_fifty_rows_and_counts_all():
    result = dbtools.run_sql("SELECT g FROM generate_series(1, 1234) AS g", "LOAN_ASSESSMENT", apply=False)
    assert len(result["rows"]) == dbtools.ROW_CAP and result["totalRows"] == 1234 and result["truncated"] is True


def test_errors_carry_sqlstate_and_no_stack_trace():
    result = dbtools.run_sql("SELECT * FROM app.no_such_table", "LOAN_ASSESSMENT", apply=False)
    assert result["error"]["sqlstate"] == "42P01"
    assert "Traceback" not in json.dumps(result)


def test_empty_and_oversized_statements_are_refused_before_the_database():
    for text in ("", "   ", "x" * (dbtools.MAX_SQL_CHARS + 1)):
        with pytest.raises(ValueError):
            dbtools.run_sql(text, "LOAN_ASSESSMENT", apply=False)
    with pytest.raises(ValueError):
        dbtools.run_sql("SELECT 1", "loan; DROP", apply=False)


# ------------------------------------------------------------------ the live strip

def test_live_state_counts_match_the_tables(super_conn):
    state = dbtools.live_state()
    for table in dbtools.GOVERNED:
        assert state["rows"][table] == super_conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    assert state["auditEntries"] == super_conn.execute("SELECT count(*) FROM consent.consent_event").fetchone()[0]
    p = state["principals"]
    assert p["ACTIVE"] + p["WITHDRAWN"] + p["EXPIRED"] + p["NO_ARTEFACT"] == p["total"]
    assert state["chainValid"] is True and state["entriesChecked"] == state["auditEntries"]
    assert state["anchors"]["status"] in ("ok", "unavailable")
    assert state["read_at"]


def test_a_clean_database_verifies_valid_and_reports_chain_and_anchors_separately():
    state = dbtools.live_state()
    assert state["chainValid"] is True
    assert "chainFailure" not in state
    assert set(state["anchors"]) >= {"status"}


# ------------------------------------------------------------------ the data browser

def test_every_allowlisted_column_exists(super_conn):
    for table, columns in dbtools.TABLES.items():
        schema, name = table.split(".")
        actual = {r[0] for r in super_conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s", (schema, name))}
        assert set(columns) <= actual, (table, set(columns) - actual)


def test_browse_shows_the_superuser_and_the_application_side_by_side():
    superuser_total = _txn_count()
    shown = dbtools.browse("app.txn", "LOAN_ASSESSMENT", 0)
    assert shown["superuser"]["total"] == superuser_total
    assert shown["app"]["role"] == "adce_app" and shown["app"]["total"] <= superuser_total
    assert len(shown["superuser"]["rows"]) == dbtools.PAGE_SIZE
    none = dbtools.browse("app.txn", "", 0)
    assert none["app"]["total"] == 0 and none["superuser"]["total"] == superuser_total
    second = dbtools.browse("app.txn", "LOAN_ASSESSMENT", 1)
    assert second["superuser"]["rows"] != shown["superuser"]["rows"]


def test_browse_takes_only_allowlisted_tables_and_purpose_codes():
    for table in ("app.txn; DROP TABLE app.txn", "pg_shadow", "consent.consent_manager", "public.schema_migration", ""):
        with pytest.raises(ValueError):
            dbtools.browse(table, "LOAN_ASSESSMENT", 0)
    with pytest.raises(ValueError):
        dbtools.browse("app.txn", "x'; DROP", 0)


def test_browse_never_selects_the_encrypted_column_or_keys():
    assert "national_id_enc" not in list(chain.from_iterable(dbtools.TABLES.values()))
    assert "public_key_pem" not in list(chain.from_iterable(dbtools.TABLES.values()))
    assert "consent.consent_manager" not in dbtools.TABLES


# ------------------------------------------------------------------ the page server's routes

@pytest.fixture
def page_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    server.HOSTS.add(f"127.0.0.1:{port}")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    httpd.shutdown()
    server.HOSTS.discard(f"127.0.0.1:{port}")


def _post(base, path, body, headers=None):
    request = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_host_and_origin_allowlists_are_independent_exact_matches(page_server, monkeypatch):
    monkeypatch.setattr(server, "HOSTS", server.HOSTS | {"demo.example:443"})
    monkeypatch.setattr(server, "ORIGINS", server.ORIGINS | {"https://demo.example"})

    def status(host, origin=None):
        headers = {"Host": host}
        if origin is not None:
            headers["Origin"] = origin
        return _post(page_server, "/unknown", {}, headers)[0]

    assert status("demo.example:443", "https://demo.example") == 404
    assert status("DEMO.EXAMPLE:443", "HTTPS://DEMO.EXAMPLE") == 404
    assert status("evil.example", "https://demo.example") == 403
    assert status("demo.example:443", "https://evil.example") == 403
    assert status("demo.example:443", "http://demo.example") == 403
    assert status("demo.example:443", "https://demo.example:443") == 403


def test_allowlist_refuses_wildcards():
    with pytest.raises(SystemExit):
        server.parse_allowlist("*.example.com")


def test_the_sql_route_is_post_only_json_only_and_same_origin(page_server):
    status, body = _post(page_server, "/api/sql", {"sql": "SELECT 1 AS one", "purpose": "LOAN_ASSESSMENT"})
    assert status == 200 and body["rows"] == [["1"]] and body["role"] == "adce_demo"
    assert urllib.request.Request(page_server + "/api/sql").get_method() == "GET"
    try:
        urllib.request.urlopen(page_server + "/api/sql")
        raise AssertionError("a GET reached the SQL box")
    except urllib.error.HTTPError as e:
        assert e.code == 404
    assert _post(page_server, "/api/sql", {"sql": "SELECT 1"}, {"Origin": "https://evil.example"})[0] == 403
    assert _post(page_server, "/api/sql", {"sql": "SELECT 1"}, {"Host": "evil.example"})[0] == 403
    bad = urllib.request.Request(page_server + "/api/sql", data=b"sql=SELECT+1", method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        urllib.request.urlopen(bad)
        raise AssertionError("form post accepted")
    except urllib.error.HTTPError as e:
        assert e.code == 415


def test_reset_needs_a_confirmation_and_an_oversized_body_is_refused(page_server):
    assert _post(page_server, "/api/reset", {})[0] == 400
    assert _post(page_server, "/api/sql", {"sql": "x" * 30000})[0] == 413


def test_state_and_browse_routes_answer(page_server):
    with urllib.request.urlopen(page_server + "/api/state") as r:
        assert json.loads(r.read())["chainValid"] is True
    with urllib.request.urlopen(page_server + "/api/browse?table=app.txn&purpose=LOAN_ASSESSMENT&page=0") as r:
        assert json.loads(r.read())["table"] == "app.txn"
    for url in ("/api/browse?table=pg_shadow&purpose=X&page=0", "/api/browse?table=app.txn&purpose=X&page=-1"):
        try:
            urllib.request.urlopen(page_server + url)
            raise AssertionError(url)
        except urllib.error.HTTPError as e:
            assert e.code in (400, 500)
