"""A backward step of the database clock does not block a consent change (migration 034).

The history triggers stamp each change with ``clock_timestamp()``. If the clock steps back between two changes of the
same artefact, the second reading is earlier than the first. Migration 030 then tried to end a version before it began,
the check constraint refused it, and the withdrawal rolled back with the consent still active.

The clock itself cannot be moved from a test, so the open versions are moved ahead of it instead: the triggers compare
the two, and see the same thing.
"""


import psycopg
import pytest

from adce.db import config
from tests.helpers import drop_principal, make_lineage
from tests.integration.test_ingestion import client, world  # noqa: F401
from tests.integration.test_lifecycle_erasure import lineages, visible, withdraw  # noqa: F401

PURPOSE = "LOAN_ASSESSMENT"
TABLES = ("consent_artefact_history", "artefact_purpose_history", "artefact_category_history")


def step_clock_back(conn, artefact_id, seconds=60):
    """What the triggers see after the clock steps back: open versions that began ``seconds`` later than it reads."""
    for table in TABLES:
        moved = conn.execute(
            f"UPDATE consent.{table} SET sys_from = clock_timestamp() + make_interval(secs => %s)"
            " WHERE artefact_id = %s AND sys_to IS NULL", (seconds, artefact_id)).rowcount
        assert moved >= 1, table


def versions(conn, table, artefact_id, columns=""):
    return conn.execute(f"SELECT sys_from, sys_to{columns} FROM consent.{table} WHERE artefact_id = %s"
                        " ORDER BY history_id", (artefact_id,)).fetchall()


@pytest.fixture
def made(super_conn):
    lineage = make_lineage(super_conn, [PURPOSE, "CROSS_SELL"])
    super_conn.commit()
    yield lineage
    super_conn.rollback()
    drop_principal(super_conn, lineage["principal_id"])
    super_conn.commit()


def test_a_signed_withdrawal_is_accepted_after_the_clock_steps_back(client, world, lineages, super_conn):  # noqa: F811
    make, ingest = lineages
    target = ingest(client, make())
    assert visible(PURPOSE, target["lineage"]) == 4
    step_clock_back(super_conn, target["artefact"])
    super_conn.commit()
    withdraw(client, world, target, target["handle"])      # asserts 202; it was 409 CONSTRAINT_REFUSED
    assert visible(PURPOSE, target["lineage"]) == 0
    events, tasks = super_conn.execute(
        "SELECT (SELECT count(*) FROM consent.consent_event WHERE artefact_id = %s AND event_type = 'WITHDRAWN'),"
        " (SELECT count(*) FROM consent.erasure_task WHERE artefact_id = %s)", (target["artefact"],) * 2).fetchone()
    assert (events, tasks) == (1, 1)


@pytest.mark.parametrize("status", ["WITHDRAWN", "EXPIRED", "SUPERSEDED"])
def test_the_old_version_closes_where_it_began_and_the_next_starts_there(super_conn, made, status):
    artefact = made["artefact_id"]
    step_clock_back(super_conn, artefact)
    super_conn.execute("UPDATE consent.consent_artefact SET status = %s WHERE artefact_id = %s", (status, artefact))
    old, new = versions(super_conn, TABLES[0], artefact, ", status::text")
    assert old[0] == old[1] == new[0]      # an empty version: no instant finds the old state after the change
    assert old[2] == "ACTIVE" and new[1:] == (None, status)


@pytest.mark.parametrize(("source", "table", "column"), [
    ("artefact_purpose", TABLES[1], "purpose_code"), ("artefact_category", TABLES[2], "category_code")])
def test_purpose_and_category_rows_can_change_after_the_clock_steps_back(super_conn, made, source, table, column):
    artefact = made["artefact_id"]
    first, second = (r[0] for r in super_conn.execute(
        f"SELECT {column} FROM consent.{source} WHERE artefact_id = %s ORDER BY 1 LIMIT 2", (artefact,)).fetchall())
    super_conn.execute(f"DELETE FROM consent.{source} WHERE artefact_id = %s AND {column} = %s", (artefact, second))
    step_clock_back(super_conn, artefact)
    super_conn.execute(f"UPDATE consent.{source} SET {column} = %s WHERE artefact_id = %s AND {column} = %s",
                       (second, artefact, first))
    rows = versions(super_conn, table, artefact, f", {column}")
    old = next(v for v in rows if v[2] == first)
    new = next(v for v in rows if v[2] == second and v[1] is None)
    assert old[0] == old[1] == new[0]
    super_conn.execute(f"DELETE FROM consent.{source} WHERE artefact_id = %s", (artefact,))
    assert all(v[1] is not None and v[1] >= v[0] for v in versions(super_conn, table, artefact))


def test_no_instant_shows_the_auditor_the_withdrawn_consent_as_active(super_conn, made):
    """The clamp must not leave a moment at which the history says the consent was both withdrawn and in force."""
    artefact, lineage = made["artefact_id"], made["lineage_id"]
    step_clock_back(super_conn, artefact, seconds=2)
    super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s", (artefact,))
    super_conn.commit()
    now = super_conn.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint").fetchone()[0]
    super_conn.execute("SELECT pg_sleep(4)")
    super_conn.commit()
    with psycopg.connect(config.auditor_dsn()) as conn:
        for instant in range(now - 1, now + 4):
            with conn.transaction():
                conn.execute(f"SET LOCAL app.as_of = '{instant}'")
                conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
                assert conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage,)).fetchone()[0] == 0


def test_an_ordinary_change_is_still_stamped_with_the_clock(super_conn, made):
    artefact = made["artefact_id"]
    before = super_conn.execute("SELECT clock_timestamp()").fetchone()[0]
    super_conn.execute("UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s", (artefact,))
    after = super_conn.execute("SELECT clock_timestamp()").fetchone()[0]
    old, new = versions(super_conn, TABLES[0], artefact)
    assert old[0] < before <= old[1] == new[0] <= after


def test_the_history_functions_keep_their_definer_rights_and_fixed_search_path(super_conn):
    rows = super_conn.execute(
        "SELECT proname, prosecdef, proconfig, has_function_privilege('adce_app', oid, 'EXECUTE') FROM pg_proc"
        " WHERE pronamespace = 'consent'::regnamespace AND proname IN"
        " ('fn_artefact_history', 'fn_purpose_history', 'fn_category_history')").fetchall()
    assert len(rows) == 3
    for name, definer, settings, callable_by_app in rows:
        assert definer and settings == ["search_path=pg_catalog, pg_temp"] and not callable_by_app, name
