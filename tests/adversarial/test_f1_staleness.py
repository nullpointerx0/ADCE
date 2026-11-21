"""F1: bounded staleness enforcement (FEATURES_V2.md F1, TESTING_V2.md F1.1 to F1.8).

Mechanism 1 is a conjunct in every adce_app policy: a transaction older than its bound
reads nothing from a governed table. Mechanism 2 is the fence worker, a role outside the
data path that terminates (or cancels) adce_app sessions whose snapshot predates a withdrawal.

Readers are separate autocommit connections to PostgreSQL as adce_app with explicit BEGIN and
COMMIT, so a snapshot can be held idle across the withdrawal. Withdrawals are committed by the
superuser, whose UPDATE fires the fence trigger exactly as the ingestion route's does.
"""

import time

import psycopg
import pytest

from adce.db import config
from adce.lifecycle import fence_worker
from tests.helpers import drop_principal, make_lineage

PURPOSE = "LOAN_ASSESSMENT"
COUNT = "SELECT count(*) FROM app.txn WHERE lineage_id = %s"


@pytest.fixture
def lineage(super_conn):
    # The worker appends FENCED events, which reference the artefact. They are removed, and the chain's
    # head put back, with the lineage (the ingestion tests' `world` fixture does the same).
    head = super_conn.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
    last_event = super_conn.execute("SELECT coalesce(max(event_id), 0) FROM consent.consent_event").fetchone()[0]
    made = make_lineage(super_conn, [PURPOSE])
    super_conn.commit()
    yield made
    super_conn.rollback()
    super_conn.execute("DELETE FROM consent.consent_event WHERE event_id > %s", (last_event,))
    super_conn.execute("UPDATE consent.audit_chain_head SET hash = %s, event_id = %s", head)
    drop_principal(super_conn, made["principal_id"])
    super_conn.commit()


@pytest.fixture
def readers():
    opened = []

    def open_reader(dsn=None):
        conn = psycopg.connect(dsn or config.app_dsn(), autocommit=True)
        opened.append(conn)
        return conn

    yield open_reader
    for conn in opened:
        try:
            conn.close()
        except psycopg.Error:
            pass


def begin(reader, lineage, isolation="REPEATABLE READ", bound=None):
    """Open a transaction, declare the purpose (and a bound), and take the snapshot with a first read."""
    reader.execute(f"BEGIN ISOLATION LEVEL {isolation}")
    reader.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
    if bound is not None:
        reader.execute(f"SET LOCAL app.max_stale_seconds = '{bound}'")
    return reader.execute(COUNT, (lineage["lineage_id"],)).fetchone()[0]


def read(reader, lineage):
    return reader.execute(COUNT, (lineage["lineage_id"],)).fetchone()[0]


def withdraw(super_conn, lineage):
    super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s",
                       (lineage["artefact_id"],))
    super_conn.commit()
    return super_conn.execute("SELECT fence_id FROM consent.withdrawal_fence WHERE artefact_id = %s",
                              (lineage["artefact_id"],)).fetchone()[0]


def fenced_events(super_conn, fence_id):
    return super_conn.execute(
        "SELECT payload->>'pid', payload->>'backendStart', payload->>'action' FROM consent.consent_event"
        " WHERE event_type = 'FENCED' AND payload->>'fenceId' = %s ORDER BY event_id", (str(fence_id),)).fetchall()


# ---------------------------------------------------------------- mechanism 1: the predicate

@pytest.mark.attack("F1.1")
def test_f1_1_a_repeatable_read_transaction_past_its_bound_reads_nothing(super_conn, lineage, readers):
    reader = readers()
    assert begin(reader, lineage, bound="1") == 3
    withdraw(super_conn, lineage)
    time.sleep(1.3)
    assert read(reader, lineage) == 0
    reader.execute("COMMIT")


@pytest.mark.attack("F1.2")
def test_f1_2_within_the_bound_the_stale_rows_are_still_visible_the_limitation_kept(super_conn, lineage, readers):
    reader = readers()
    started = time.monotonic()
    assert begin(reader, lineage, bound="2") == 3
    withdraw(super_conn, lineage)
    still = read(reader, lineage)
    assert time.monotonic() - started < 2, "the read came after the bound; the test did not run as designed"
    assert still == 3
    reader.execute("COMMIT")


@pytest.mark.attack("F1.3")
def test_f1_3_a_read_committed_transaction_sees_the_withdrawal_at_once(super_conn, lineage, readers):
    reader = readers()
    assert begin(reader, lineage, isolation="READ COMMITTED") == 3
    withdraw(super_conn, lineage)
    assert read(reader, lineage) == 0
    reader.execute("COMMIT")


@pytest.mark.attack("F1.7")
@pytest.mark.parametrize("bound", ["0", "-1"])
def test_f1_7_a_zero_or_negative_bound_fails_closed(lineage, readers, bound):
    reader = readers()
    assert begin(reader, lineage, bound=bound) == 0
    assert read(reader, lineage) == 0
    reader.execute("COMMIT")


@pytest.mark.attack("F1.7")
@pytest.mark.parametrize("bound", ["abc", "1.5", "99999999999", "1 hour"])
def test_f1_7_a_bound_that_is_not_an_integer_returns_no_rows_never_more(lineage, readers, bound):
    reader = readers()
    reader.execute("BEGIN")
    reader.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
    reader.execute(f"SET LOCAL app.max_stale_seconds = '{bound}'")
    with pytest.raises(psycopg.Error):
        reader.execute(COUNT, (lineage["lineage_id"],)).fetchone()
    reader.execute("ROLLBACK")


def test_f1_7_an_unset_bound_takes_the_policy_default_not_zero_rows(lineage, readers):
    reader = readers()
    assert begin(reader, lineage) == 3
    reader.execute("COMMIT")
    # An empty setting is what a pooled connection holds after a transaction-local SET ended.
    reader.execute("BEGIN")
    reader.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
    reader.execute("SET LOCAL app.max_stale_seconds = ''")
    assert read(reader, lineage) == 3
    reader.execute("COMMIT")


def test_f1_a_session_can_raise_its_own_bound_the_stated_limit(super_conn, lineage, readers):
    """Mechanism 1 is declared per session, like the purpose: a session may lift its own bound.
    Mechanism 2 does not depend on the session, which is why both exist."""
    reader = readers()
    assert begin(reader, lineage, bound="1") == 3
    withdraw(super_conn, lineage)
    time.sleep(1.3)
    assert read(reader, lineage) == 0
    reader.execute("SET LOCAL app.max_stale_seconds = '3600'")
    assert read(reader, lineage) == 3       # the stale snapshot, served again under the raised bound
    reader.execute("COMMIT")


def test_f1_the_bound_does_not_apply_to_the_lifecycle_role(super_conn, lineage, readers):
    """The erasure worker has to find rows whatever the age of its transaction."""
    reader = readers(config.lifecycle_dsn())
    reader.execute("BEGIN")
    time.sleep(1.2)
    reader.execute("SET LOCAL app.max_stale_seconds = '0'")
    rows = reader.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage["lineage_id"],)).fetchone()[0]
    reader.execute("COMMIT")
    assert rows == 0                        # the lifecycle role sees only what is erasable: a live lineage is not
    withdraw(super_conn, lineage)
    reader.execute("BEGIN")
    reader.execute("SET LOCAL app.max_stale_seconds = '0'")
    rows = reader.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage["lineage_id"],)).fetchone()[0]
    reader.execute("COMMIT")
    assert rows == 3                        # erasable now, and the zero bound did not hide it


# ---------------------------------------------------------------- the fence trigger

def test_a_withdrawal_writes_one_fence_and_nothing_else_does(super_conn, lineage):
    assert super_conn.execute("SELECT count(*) FROM consent.withdrawal_fence WHERE artefact_id = %s",
                              (lineage["artefact_id"],)).fetchone()[0] == 0
    fence_id = withdraw(super_conn, lineage)
    row = super_conn.execute(
        "SELECT lineage_id, fence_xid IS NOT NULL, processed_at FROM consent.withdrawal_fence WHERE fence_id = %s",
        (fence_id,)).fetchone()
    assert row == (lineage["lineage_id"], True, None)
    # Neither supersession nor a second UPDATE of the same artefact writes another.
    super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s",
                       (lineage["artefact_id"],))
    super_conn.commit()
    assert super_conn.execute("SELECT count(*) FROM consent.withdrawal_fence WHERE artefact_id = %s",
                              (lineage["artefact_id"],)).fetchone()[0] == 1


# ---------------------------------------------------------------- mechanism 2: the fence worker

@pytest.mark.attack("F1.4")
def test_f1_4_a_stale_session_is_terminated_and_a_fenced_event_written(super_conn, lineage, readers):
    reader = readers()
    assert begin(reader, lineage) == 3
    fence_id = withdraw(super_conn, lineage)
    result = fence_worker.run_once(action="terminate", only=[fence_id])
    assert result["sessions_actioned"] >= 1
    with pytest.raises(psycopg.OperationalError):
        reader.execute("SELECT 1")
    events = fenced_events(super_conn, fence_id)
    assert len(events) == result["sessions_actioned"] and all(e[2] == "terminate" for e in events)
    done = super_conn.execute("SELECT processed_at IS NOT NULL, sessions_actioned FROM consent.withdrawal_fence"
                              " WHERE fence_id = %s", (fence_id,)).fetchone()
    assert done == (True, result["sessions_actioned"])


@pytest.mark.attack("F1.5")
def test_f1_5_a_session_that_began_after_the_fence_is_not_actioned(super_conn, lineage, readers):
    fence_id = withdraw(super_conn, lineage)
    reader = readers()
    assert begin(reader, lineage) == 0          # its snapshot is after the withdrawal
    result = fence_worker.run_once(action="terminate", only=[fence_id])
    assert result["sessions_actioned"] == 0
    assert reader.execute("SELECT 1").fetchone() == (1,)
    reader.execute("COMMIT")


def test_f1_only_adce_app_sessions_are_signalled(super_conn, lineage, readers):
    other = readers(config.ingest_dsn())
    other.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
    other.execute("SELECT count(*) FROM consent.consent_artefact").fetchone()
    fence_id = withdraw(super_conn, lineage)
    result = fence_worker.run_once(action="terminate", only=[fence_id])
    assert other.execute("SELECT 1").fetchone() == (1,)
    assert result["sessions_actioned"] == 0
    other.execute("COMMIT")


def test_f1_cancel_does_not_bound_an_idle_session_the_stated_limit(super_conn, lineage, readers):
    """pg_cancel_backend interrupts a running query. A session idle in a transaction has none,
    so the default action 'cancel' leaves the commonest stale reader alone; only 'terminate' ends it."""
    reader = readers()
    assert begin(reader, lineage) == 3
    fence_id = withdraw(super_conn, lineage)
    result = fence_worker.run_once(action="cancel", only=[fence_id])
    assert result["sessions_seen"] >= 1
    assert read(reader, lineage) == 3           # still alive, still serving the stale snapshot
    reader.execute("COMMIT")


@pytest.mark.attack("F1.6")
@pytest.mark.parametrize("table", ["app.txn", "app.customer", "app.account", "app.loan_application",
                                   "consent.consent_artefact", "consent.data_principal"])
def test_f1_6_the_fence_role_cannot_read_governed_or_consent_tables(table):
    with psycopg.connect(config.fence_dsn()) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(f"SELECT 1 FROM {table} LIMIT 1")


@pytest.mark.attack("F1.8")
@pytest.mark.parametrize("crash", ["decided", "signalled"])
def test_f1_8_a_worker_that_crashes_is_resumed_without_duplicates(super_conn, lineage, readers, crash):
    reader = readers()
    assert begin(reader, lineage) == 3
    fence_id = withdraw(super_conn, lineage)
    with pytest.raises(fence_worker.Crash):
        fence_worker.run_once(action="terminate", only=[fence_id], fail_after=crash)
    pending = super_conn.execute("SELECT processed_at FROM consent.withdrawal_fence WHERE fence_id = %s",
                                 (fence_id,)).fetchone()[0]
    assert pending is None                       # the fence is still unprocessed
    first = fenced_events(super_conn, fence_id)
    assert len(first) >= 1                       # the decision was recorded before any signal
    result = fence_worker.run_once(action="terminate", only=[fence_id])
    assert fenced_events(super_conn, fence_id) == first          # nothing duplicated, nothing lost
    with pytest.raises(psycopg.OperationalError):
        reader.execute("SELECT 1")               # and the session is gone whichever step crashed
    assert super_conn.execute("SELECT processed_at IS NOT NULL FROM consent.withdrawal_fence WHERE fence_id = %s",
                              (fence_id,)).fetchone()[0]
    assert result["fences"] == 1
    again = fence_worker.run_once(action="terminate", only=[fence_id])
    assert again["fences"] == 0                  # a processed fence is not processed twice


# ---------------------------------------------------------------- the new access paths

@pytest.mark.parametrize("dsn_name", ["app_dsn", "ingest_dsn", "lifecycle_dsn"])
def test_the_runtime_roles_have_no_access_to_the_fence_table(dsn_name):
    with psycopg.connect(getattr(config, dsn_name)()) as conn:
        for statement in ("SELECT * FROM consent.withdrawal_fence", "DELETE FROM consent.withdrawal_fence",
                          "UPDATE consent.withdrawal_fence SET processed_at = now()"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
            conn.rollback()


def test_the_fence_role_can_mark_a_fence_processed_and_nothing_more(super_conn, lineage):
    fence_id = withdraw(super_conn, lineage)
    with psycopg.connect(config.fence_dsn()) as conn:
        conn.execute("UPDATE consent.withdrawal_fence SET processed_at = now() WHERE fence_id = %s", (fence_id,))
        conn.commit()
        for statement in (
            "UPDATE consent.withdrawal_fence SET fence_xid = pg_current_xact_id() WHERE fence_id = %s",
            "UPDATE consent.withdrawal_fence SET artefact_id = artefact_id WHERE fence_id = %s",
            "DELETE FROM consent.withdrawal_fence WHERE fence_id = %s",
            ("INSERT INTO consent.withdrawal_fence (artefact_id, lineage_id, fence_xid)"
             " SELECT artefact_id, lineage_id, fence_xid FROM consent.withdrawal_fence WHERE fence_id = %s"),
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement, (fence_id,))
            conn.rollback()


def test_the_fence_trigger_function_is_not_executable_by_the_runtime_roles(super_conn):
    for role in ("adce_app", "adce_ingest", "adce_lifecycle", "adce_fence"):
        assert super_conn.execute(
            "SELECT has_function_privilege(%s, 'consent.withdrawal_fence_insert()', 'EXECUTE')",
            (role,)).fetchone()[0] is False, role


def test_the_fence_role_is_not_a_superuser_and_is_not_the_owner():
    with psycopg.connect(config.owner_dsn()) as conn:
        row = conn.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls,"
            " pg_has_role('adce_fence', 'pg_signal_backend', 'MEMBER'),"
            " pg_has_role('adce_fence', 'pg_read_all_stats', 'MEMBER')"
            " FROM pg_roles WHERE rolname = 'adce_fence'").fetchone()
    assert row == (False, False, False, False, True, True)
