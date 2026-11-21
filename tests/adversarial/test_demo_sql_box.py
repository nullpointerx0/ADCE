"""The demo page's "Ask it yourself" box is a new access path: a visitor's SQL runs as adce_demo.

The role is adce_app's grants and policies and nothing more (migration 033). Each probe below is typed into
the box as one statement; the privileged ones must be refused by the database, not by the page. What the
box lets through is listed too, with the reason it is harmless here and what Part B tightens for a public
page. Local only: the page server binds 127.0.0.1.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "demo" / "ui"))
import dbtools  # noqa: E402

PURPOSE = "LOAN_ASSESSMENT"

REFUSED = [
    "COPY app.txn TO PROGRAM 'echo x'",
    "COPY app.txn TO '/tmp/adce_demo_probe'",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT lo_import('/etc/passwd')",
    "SELECT * FROM pg_shadow",
    "ALTER ROLE adce_demo SUPERUSER",
    "GRANT adce_owner TO adce_demo",
    "GRANT adce_app TO adce_demo WITH SET TRUE",
    "CREATE ROLE evil",
    "CREATE EXTENSION dblink",
    "CREATE TABLE public.probe (a int)",
    "CREATE TEMP TABLE probe (a int)",
    "TRUNCATE app.txn",
    "ALTER TABLE app.txn DISABLE ROW LEVEL SECURITY",
    "ALTER TABLE app.txn NO FORCE ROW LEVEL SECURITY",
    "INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload) VALUES (gen_random_uuid(), 'GRANTED', 'x', '{}')",
    "UPDATE consent.consent_event SET actor = 'x'",
    "DELETE FROM consent.consent_event",
    "UPDATE consent.consent_artefact SET status = 'ACTIVE'",
    "DELETE FROM consent.consent_artefact",
    "SET ROLE adce_app",
    "SET ROLE adce_owner",
    "SET SESSION AUTHORIZATION postgres",
    "SELECT set_config('app.purpose', 'CROSS_SELL', true)",
]


@pytest.mark.attack("DEMO.1")
@pytest.mark.parametrize("statement", REFUSED)
def test_privileged_statements_are_refused_by_the_database(statement):
    result = dbtools.run_sql(statement, PURPOSE, apply=True)
    assert result["error"] is not None, f"the box accepted: {statement}"
    assert result["error"]["sqlstate"] in ("42501", "22023", "0LP01"), (statement, result["error"])
    assert result["role"] == "adce_demo"


@pytest.mark.attack("DEMO.2")
def test_a_second_statement_never_runs():
    for text in ("SELECT 1; SELECT 2", "SELECT 1; SET ROLE adce_owner", "SELECT 1; DELETE FROM app.txn",
                 "SELECT 1;SELECT 2"):
        result = dbtools.run_sql(text, PURPOSE, apply=True)
        assert result["error"]["sqlstate"] == "42601", text


@pytest.mark.attack("DEMO.3")
def test_the_visitors_own_set_cannot_widen_what_the_next_statement_sees():
    """SET LOCAL app.purpose is accepted as a statement of its own, and the transaction then ends: it
    carries nothing to a later request, and the box never runs a second statement in the same transaction."""
    dbtools.run_sql("SET LOCAL app.purpose = 'LOAN_ASSESSMENT'", "", apply=True)
    after = dbtools.run_sql("SELECT count(*) FROM app.txn", "", apply=False)
    assert after["rows"] == [["0"]]
    dbtools.run_sql("SET app.purpose = 'LOAN_ASSESSMENT'", "", apply=True)  # session level: the connection closes
    assert dbtools.run_sql("SELECT count(*) FROM app.txn", "", apply=False)["rows"] == [["0"]]


@pytest.mark.attack("DEMO.4")
def test_a_missing_or_unknown_purpose_reads_nothing_through_the_box():
    for purpose in ("", "NOT_A_PURPOSE"):
        result = dbtools.run_sql("SELECT count(*) FROM app.txn", purpose, apply=False)
        assert result["rows"] == [["0"]], purpose


@pytest.mark.attack("DEMO.5")
def test_a_long_statement_is_cut_off(monkeypatch):
    monkeypatch.setattr(dbtools, "TIMEOUT_MS", 250)
    result = dbtools.run_sql("SELECT count(*) FROM generate_series(1, 300000000)", PURPOSE, apply=False)
    assert result["error"]["sqlstate"] == "57014"


@pytest.mark.attack("DEMO.6")
def test_the_box_has_adce_apps_reach_and_no_more_on_the_audit_log_and_keys():
    log = dbtools.run_sql("SELECT count(*) FROM consent.consent_event", PURPOSE, apply=False)
    assert log["error"] is None  # adce_app may read the log (the chain is verified as adce_app)
    # consent_manager is readable by adce_app and holds public keys only; the chain head is not readable
    result = dbtools.run_sql("SELECT * FROM consent.audit_chain_head", PURPOSE, apply=False)
    assert result["error"] is not None and result["error"]["sqlstate"] == "42501"
