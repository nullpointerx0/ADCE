"""F5: authorisation time travel (FEATURES_V2.md F5, TESTING_V2.md F5.1 to F5.8).

A bitemporal history of artefact state (system time ``sys_from``/``sys_to``, kept by triggers; the artefact's own
consent window is application time) and a role, ``adce_auditor``, whose read policy is the enforcement predicate
evaluated at an instant the session declares in ``app.as_of`` (integer epoch seconds, gate G2, 2026-11-21).
The guardrail is structural: ``adce_app``'s policies have no as-of branch, so the setting does nothing for it.

Everything runs against a real connection as the role under test; the setting is declared with SET LOCAL as an
application would. Times are whole seconds, so a test waits long enough that an instant it names falls clearly
inside one state.
"""

import random
import time
import uuid

import psycopg
import pytest

from adce.compiler import semantics
from adce.db import config
from tests.helpers import drop_principal, insert_artefact, make_lineage

PURPOSE = "LOAN_ASSESSMENT"
COUNT = "SELECT count(*) FROM app.txn WHERE lineage_id = %s"


def epoch(conn) -> int:
    return int(conn.execute("SELECT floor(extract(epoch FROM clock_timestamp()))").fetchone()[0])


def as_auditor(at, lineage, purpose=PURPOSE, dsn=None):
    with psycopg.connect(dsn or config.auditor_dsn()) as conn, conn.transaction():
        if at is not None:
            conn.execute(f"SET LOCAL app.as_of = '{at}'")
        if purpose:
            conn.execute(f"SET LOCAL app.purpose = '{purpose}'")
        return conn.execute(COUNT, (lineage["lineage_id"],)).fetchone()[0]


def as_app(lineage, purpose=PURPOSE, as_of=None):
    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        conn.execute(f"SET LOCAL app.purpose = '{purpose}'")
        if as_of is not None:
            conn.execute(f"SET LOCAL app.as_of = '{as_of}'")
        return conn.execute(COUNT, (lineage["lineage_id"],)).fetchone()[0]


@pytest.fixture
def lineage(super_conn):
    made = make_lineage(super_conn, [PURPOSE])
    super_conn.commit()
    yield made
    super_conn.rollback()
    drop_principal(super_conn, made["principal_id"])
    super_conn.commit()


def withdraw(super_conn, lineage):
    super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s",
                       (lineage["artefact_id"],))
    super_conn.commit()


# ---------------------------------------------------------------- the guardrail and the feature

@pytest.mark.attack("F5.1")
def test_f5_1_an_auditor_sees_the_rows_as_they_were_before_a_withdrawal(super_conn, lineage):
    time.sleep(1.2)
    before = epoch(super_conn)
    time.sleep(1.2)
    withdraw(super_conn, lineage)
    time.sleep(1.2)
    after = epoch(super_conn)
    assert as_auditor(before, lineage) == 3          # authorised then
    assert as_auditor(after, lineage) == 0           # withdrawn by then
    assert as_app(lineage) == 0                       # and refused now, by the ordinary predicate


@pytest.mark.attack("F5.2")
def test_f5_2_adce_app_setting_as_of_changes_nothing(super_conn, lineage):
    """The important one. The setting is inert for adce_app: its policies have no as-of branch."""
    time.sleep(1.2)
    before = epoch(super_conn)
    time.sleep(1.2)
    withdraw(super_conn, lineage)
    assert as_app(lineage, as_of=before) == 0        # a moment before the withdrawal does not bring the rows back
    assert as_app(lineage, as_of=1) == 0             # nor does 1970
    assert as_app(lineage, as_of=before) == as_app(lineage)


def test_f5_2_and_the_other_way_the_setting_does_not_hide_current_rows_from_adce_app(lineage):
    assert as_app(lineage) == 3
    assert as_app(lineage, as_of=1) == 3              # an instant before the lineage existed: still the current state


def test_f5_2_the_guardrail_is_in_the_installed_policies_not_in_application_code(app_conn):
    """The text of adce_app's policies never mentions the setting or a history table."""
    rows = app_conn.execute("SELECT pg_get_expr(polqual, polrelid), pg_get_expr(polwithcheck, polrelid), polname"
                            " FROM pg_policy p JOIN pg_roles r ON r.oid = ANY(p.polroles) WHERE r.rolname = 'adce_app'").fetchall()
    assert rows, "no adce_app policies"
    for qual, check, name in rows:
        text = f"{qual} {check}"
        assert "as_of" not in text and "_history" not in text, name


@pytest.mark.attack("F5.3")
def test_f5_3_after_a_supersession_that_narrowed_purposes_the_then_current_purposes_apply(super_conn):
    made = make_lineage(super_conn, [PURPOSE, "CROSS_SELL"])
    super_conn.commit()
    try:
        time.sleep(1.2)
        then = epoch(super_conn)
        time.sleep(1.2)
        super_conn.execute("UPDATE consent.consent_artefact SET status = 'SUPERSEDED' WHERE artefact_id = %s", (made["artefact_id"],))
        successor = insert_artefact(super_conn, made["principal_id"], [PURPOSE], supersedes=made["artefact_id"])
        super_conn.commit()
        time.sleep(1.2)
        now = epoch(super_conn)
        assert successor
        assert as_auditor(then, made, "CROSS_SELL") == 3     # allowed then, by the purpose set of that time
        assert as_auditor(now, made, "CROSS_SELL") == 0      # refused after the narrowing
        assert as_auditor(now, made, PURPOSE) == 3           # the surviving purpose still reads
        assert as_app(made, "CROSS_SELL") == 0               # and the current state agrees with the later instant
    finally:
        super_conn.rollback()
        drop_principal(super_conn, made["principal_id"])
        super_conn.commit()


@pytest.mark.attack("F5.4")
def test_f5_4_the_auditor_can_write_nothing(super_conn, lineage):
    with psycopg.connect(config.auditor_dsn()) as conn:
        for statement in (
            ("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
             " VALUES (1, 1, now(), 'X', gen_random_uuid(), gen_random_uuid())"),
            "UPDATE app.txn SET amount = 0", "DELETE FROM app.txn",
            "UPDATE consent.consent_artefact SET status = 'ACTIVE'", "DELETE FROM consent.consent_artefact_history",
            ("INSERT INTO consent.consent_artefact_history (artefact_id, lineage_id, status, consent_start, consent_expiry,"
             " data_life_days, sys_from) VALUES (gen_random_uuid(), gen_random_uuid(), 'ACTIVE', now(), now(), 1, now())"),
            "INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload) VALUES (gen_random_uuid(), 'GRANTED', 'x', '{}')",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
            conn.rollback()


@pytest.mark.attack("F5.5")
def test_f5_5_an_instant_in_the_future_is_refused_not_clamped_to_now(super_conn, lineage):
    future = epoch(super_conn) + 3600
    assert as_app(lineage) == 3                       # the current state would give rows if the instant were clamped
    assert as_auditor(future, lineage) == 0


@pytest.mark.parametrize("bad", ["abc", "1.5", "12 hours", "99999999999999999999"])
def test_f5_an_instant_that_is_not_an_integer_returns_nothing_never_more(lineage, bad):
    with psycopg.connect(config.auditor_dsn()) as conn:
        conn.execute("BEGIN")
        conn.execute(f"SET LOCAL app.as_of = '{bad}'")
        conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        with pytest.raises(psycopg.Error):
            conn.execute(COUNT, (lineage["lineage_id"],)).fetchone()


def test_f5_an_auditor_without_an_instant_or_without_a_purpose_sees_nothing(lineage):
    assert as_auditor(None, lineage) == 0
    assert as_auditor(int(time.time()), lineage, purpose=None) == 0
    assert as_auditor("", lineage) == 0


# ---------------------------------------------------------------- history completeness (the trigger's property)

def _state(conn):
    return (
        {tuple(map(str, r)) for r in conn.execute(
            "SELECT artefact_id, lineage_id, status::text, consent_start, consent_expiry, data_life_days"
            " FROM consent.consent_artefact WHERE source_doc_id LIKE 'f5-history:%'")},
        {tuple(map(str, r)) for r in conn.execute(
            "SELECT p.artefact_id, p.purpose_code FROM consent.artefact_purpose p"
            " JOIN consent.consent_artefact a USING (artefact_id) WHERE a.source_doc_id LIKE 'f5-history:%'")},
        {tuple(map(str, r)) for r in conn.execute(
            "SELECT c.artefact_id, c.category_code FROM consent.artefact_category c"
            " JOIN consent.consent_artefact a USING (artefact_id) WHERE a.source_doc_id LIKE 'f5-history:%'")},
    )


@pytest.mark.attack("F5.7")
def test_f5_7_the_history_reconstructs_the_state_at_random_instants(super_conn):
    """Trigger correctness, by test and not by SMT: for 200 random instants the state read from the history equals the
    state the harness recorded independently, in the transaction that made each change. Instants within 150 ms of a
    change are not asked about: the trigger stamps a change just before its commit, so that sliver is ambiguous."""
    rng = random.Random(7)
    principal = uuid.uuid4()
    super_conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)",
                       (principal, f"f5-{principal}@testcm"))
    super_conn.commit()
    ids = []
    snapshots = []        # (recorded_at epoch float, state)

    def record():
        at = super_conn.execute("SELECT extract(epoch FROM clock_timestamp())").fetchone()[0]
        snapshots.append((float(at), _state(super_conn)))

    def tag(a):
        return f"f5-history:{a}"

    def new_artefact(purposes, categories):
        a = insert_artefact(super_conn, principal, purposes, categories=categories)
        super_conn.execute("UPDATE consent.consent_artefact SET source_doc_id = %s WHERE artefact_id = %s", (tag(a), a))
        ids.append(a)
        return a

    try:
        snapshots.append((float(super_conn.execute("SELECT extract(epoch FROM clock_timestamp())").fetchone()[0]), _state(super_conn)))
        steps = [
            lambda: new_artefact([PURPOSE], ["BANK_TRANSACTIONS"]),
            lambda: new_artefact(["CROSS_SELL"], ["ACCOUNT_DETAILS", "CONTACT_DETAILS"]),
            lambda: super_conn.execute("INSERT INTO consent.artefact_purpose VALUES (%s, 'CROSS_SELL')", (ids[0],)),
            lambda: super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s", (ids[1],)),
            lambda: super_conn.execute("DELETE FROM consent.artefact_purpose WHERE artefact_id = %s AND purpose_code = 'CROSS_SELL'", (ids[0],)),
            lambda: super_conn.execute("INSERT INTO consent.artefact_category VALUES (%s, 'LOAN_DETAILS')", (ids[0],)),
            lambda: new_artefact([PURPOSE], ["LOAN_DETAILS"]),
            lambda: super_conn.execute("UPDATE consent.consent_artefact SET status = 'EXPIRED' WHERE artefact_id = %s", (ids[0],)),
            lambda: super_conn.execute("DELETE FROM consent.artefact_category WHERE artefact_id = %s AND category_code = 'LOAN_DETAILS'", (ids[0],)),
            lambda: super_conn.execute("UPDATE consent.consent_artefact SET data_life_days = 10 WHERE artefact_id = %s", (ids[2],)),
        ]
        for step in steps:
            time.sleep(0.45)
            step()
            record()
            super_conn.commit()
        time.sleep(0.45)
        start, end = snapshots[0][0] + 0.2, snapshots[-1][0] + 0.4
        checked = 0
        while checked < 200:
            instant = rng.uniform(start, end)
            if any(abs(instant - t) < 0.15 for t, _ in snapshots[1:]):
                continue
            expected = [s for t, s in snapshots if t <= instant][-1]
            at = f"to_timestamp({instant!r})"
            valid = lambda a, at=at: f"{a}.sys_from <= {at} AND ({a}.sys_to IS NULL OR {at} < {a}.sys_to)"
            ids_text = ", ".join(f"'{i}'" for i in ids)
            rebuilt = (
                {tuple(map(str, r)) for r in super_conn.execute(
                    "SELECT h.artefact_id, h.lineage_id, h.status::text, h.consent_start, h.consent_expiry, h.data_life_days"
                    f" FROM consent.consent_artefact_history h WHERE h.artefact_id IN ({ids_text}) AND {valid('h')}")},
                {tuple(map(str, r)) for r in super_conn.execute(
                    f"SELECT h.artefact_id, h.purpose_code FROM consent.artefact_purpose_history h WHERE h.artefact_id IN ({ids_text}) AND {valid('h')}")},
                {tuple(map(str, r)) for r in super_conn.execute(
                    f"SELECT h.artefact_id, h.category_code FROM consent.artefact_category_history h WHERE h.artefact_id IN ({ids_text}) AND {valid('h')}")},
            )
            assert rebuilt == expected, f"instant {instant}"
            checked += 1
        super_conn.commit()
    finally:
        super_conn.rollback()
        super_conn.execute("DELETE FROM consent.artefact_purpose WHERE artefact_id = ANY(%s)", (ids,))
        super_conn.execute("DELETE FROM consent.artefact_category WHERE artefact_id = ANY(%s)", (ids,))
        super_conn.execute("DELETE FROM consent.consent_artefact WHERE principal_id = %s", (principal,))
        super_conn.execute("DELETE FROM consent.data_principal WHERE principal_id = %s", (principal,))
        super_conn.commit()


def test_f5_a_change_writes_history_on_all_three_tables_and_closes_the_old_version(super_conn):
    principal = uuid.uuid4()
    super_conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)",
                       (principal, f"f5-{principal}@testcm"))
    a = insert_artefact(super_conn, principal, [PURPOSE], categories=["BANK_TRANSACTIONS"])
    try:
        rows = lambda table: super_conn.execute(
            f"SELECT count(*), count(*) FILTER (WHERE sys_to IS NULL) FROM consent.{table} WHERE artefact_id = %s", (a,)).fetchone()
        assert rows("consent_artefact_history") == (1, 1)
        assert rows("artefact_purpose_history") == (1, 1) and rows("artefact_category_history") == (1, 1)
        time.sleep(0.05)
        super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s", (a,))
        assert rows("consent_artefact_history") == (2, 1)       # the old version closed, a new one open
        super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s", (a,))
        assert rows("consent_artefact_history") == (2, 1)       # an UPDATE that changes nothing the predicate reads adds nothing
        super_conn.execute("DELETE FROM consent.artefact_purpose WHERE artefact_id = %s", (a,))
        assert rows("artefact_purpose_history") == (1, 0)       # closed, not deleted
    finally:
        super_conn.rollback()


# ---------------------------------------------------------------- the role

def test_f5_the_auditor_role_is_read_only_and_not_privileged(super_conn):
    row = super_conn.execute(
        "SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls FROM pg_roles WHERE rolname = 'adce_auditor'").fetchone()
    assert row == (False, False, False, False)
    tables = ["app.txn", "app.account", "app.customer", "app.loan_application", "consent.consent_artefact",
              "consent.consent_artefact_history", "consent.artefact_purpose_history", "consent.artefact_category_history",
              "consent.consent_event"]
    for table in tables:
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert super_conn.execute("SELECT has_table_privilege('adce_auditor', %s, %s)", (table, privilege)).fetchone()[0] is False, (table, privilege)
    assert super_conn.execute("SELECT has_function_privilege('adce_auditor', 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE')").fetchone()[0] is False


def test_f5_8_the_current_predicate_is_unchanged_when_no_instant_is_declared(app_conn):
    """adce_app's policies are the v1 text: the same rendering as before F5, nothing about time travel in it."""
    stored = app_conn.execute(
        "SELECT pg_get_expr(polqual, polrelid) FROM pg_policy p JOIN pg_roles r ON r.oid = ANY(p.polroles)"
        " WHERE r.rolname = 'adce_app' AND polcmd = 'r' AND polrelid = 'app.txn'::regclass").fetchone()[0]
    assert "history" not in stored and "as_of" not in stored
    plan = "\n".join(r[0] for r in app_conn.execute("EXPLAIN SELECT count(*) FROM app.txn"))
    assert "history" not in plan


def test_f5_the_auditor_policy_is_rendered_from_the_same_module_as_the_others():
    text = semantics.authorises_read_as_of_sql("app.txn", "BANK_TRANSACTIONS")
    assert "app.as_of" in text and "consent_artefact_history" in text and "artefact_purpose_history" in text
    assert "to_timestamp" in text
    assert semantics.authorises_read_sql("app.txn", "BANK_TRANSACTIONS") != text


# ---------------------------------------------------------------- replay

@pytest.mark.attack("F5.6")
def test_f5_6_replay_gives_the_right_verdict_both_ways(super_conn):
    from adce.api import replay

    made = make_lineage(super_conn, [PURPOSE, "CROSS_SELL"])
    super_conn.commit()
    try:
        time.sleep(1.2)
        then = epoch(super_conn)
        time.sleep(1.2)
        super_conn.execute("UPDATE consent.consent_artefact SET status = 'SUPERSEDED' WHERE artefact_id = %s", (made["artefact_id"],))
        successor = insert_artefact(super_conn, made["principal_id"], [PURPOSE], supersedes=made["artefact_id"])
        super_conn.commit()
        time.sleep(1.2)
        later = epoch(super_conn)
        authorised = replay.replay(lineage_id=str(made["lineage_id"]), purpose="CROSS_SELL", category="BANK_TRANSACTIONS", at=then)
        refused = replay.replay(lineage_id=str(made["lineage_id"]), purpose="CROSS_SELL", category="BANK_TRANSACTIONS", at=later)
        assert authorised["authorised"] is True and authorised["artefactId"] == str(made["artefact_id"])
        assert refused["authorised"] is False
        assert "CROSS_SELL" not in refused["purposesThen"] and PURPOSE in refused["purposesThen"]
        assert refused["artefactId"] == str(successor)       # the version in force then, which no longer covers the purpose
        assert authorised["rowsVisibleThen"] == 3 and refused["rowsVisibleThen"] == 0
    finally:
        super_conn.rollback()
        drop_principal(super_conn, made["principal_id"])
        super_conn.commit()


def test_f5_replay_over_http_records_a_denied_attempt_by_a_non_auditor_role(super_conn, lineage):
    from fastapi.testclient import TestClient

    from adce.api.main import app

    client = TestClient(app)
    body = {"lineageId": str(lineage["lineage_id"]), "purpose": PURPOSE, "category": "BANK_TRANSACTIONS", "at": epoch(super_conn) - 5}
    ok = client.post("/v1/audit/replay", json=body)
    assert ok.status_code == 200 and "authorised" in ok.json()
    head = super_conn.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
    last = super_conn.execute("SELECT coalesce(max(event_id), 0) FROM consent.consent_event").fetchone()[0]
    super_conn.commit()
    try:
        denied = client.post("/v1/audit/replay", json={**body, "asRole": "adce_app"})
        assert denied.status_code == 403 and denied.json()["error"] == "AS_OF_DENIED"
        count = super_conn.execute("SELECT count(*) FROM consent.consent_event WHERE event_type = 'AS_OF_DENIED'"
                                   " AND event_id > %s", (last,)).fetchone()[0]
        assert count == 1
    finally:
        super_conn.rollback()
        super_conn.execute("DELETE FROM consent.consent_event WHERE event_id > %s", (last,))
        super_conn.execute("UPDATE consent.audit_chain_head SET hash = %s, event_id = %s", head)
        super_conn.commit()
