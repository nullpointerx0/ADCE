"""Bounded purpose and category sets, and bounded codes (migration 017).

The document schema caps purposes at 32 and categories at 16; the database
enforces the same caps on every state, so the faithfulness proof may assume
them (semantics.ASSUMPTIONS). The race test is what makes "every state" true
under READ COMMITTED: two writers that each see cap - 1 rows must not both
add one.
"""

import json
import threading
import time
import uuid
from importlib import resources

import psycopg
import pytest
from psycopg import errors

from adce.db import config
from tests.helpers import insert_artefact

CODES = [f"CAP_TEST_{a}{b}" for a in "ABCDEFGHIJ" for b in "ABCDEFGHIJ"][:33]


def _schema_cap(member: str) -> int:
    schema = json.loads(resources.files("adce.ingest").joinpath(
        "schemas", "consent_artefact.json").read_text())
    return schema["properties"][member]["maxItems"]


@pytest.mark.parametrize("table, member", [("artefact_purpose", "purposes"),
                                           ("artefact_category", "categories")])
def test_the_database_cap_is_the_schema_cap(super_conn, table, member):
    tgargs = super_conn.execute(
        "SELECT encode(tgargs, 'escape') FROM pg_trigger"
        " WHERE tgrelid = %s::regclass AND NOT tgisinternal",
        (f"consent.{table}",),
    ).fetchone()[0]
    assert int(tgargs.removesuffix("\\000")) == _schema_cap(member)


def _principal(conn):
    principal = uuid.uuid4()
    conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)",
                 (principal, f"cap-{principal}@testcm"))
    return principal


def test_a_33rd_purpose_is_refused(super_conn, seeded):
    with super_conn.transaction(force_rollback=True):
        super_conn.execute(
            "INSERT INTO consent.purpose SELECT unnest(%s::text[]), 'cap test', 30", (CODES,))
        artefact = insert_artefact(super_conn, _principal(super_conn), CODES[:32])
        with pytest.raises(errors.CheckViolation), super_conn.transaction():
            super_conn.execute("INSERT INTO consent.artefact_purpose VALUES (%s, %s)",
                               (artefact, CODES[32]))


def test_a_17th_category_is_refused(super_conn, seeded):
    with super_conn.transaction(force_rollback=True):
        super_conn.execute(
            "INSERT INTO consent.data_category (category_code, description)"
            " SELECT unnest(%s::text[]), 'cap test'", (CODES[:17],))
        artefact = insert_artefact(super_conn, _principal(super_conn), ["LOAN_ASSESSMENT"],
                                   categories=CODES[:16])
        with pytest.raises(errors.CheckViolation), super_conn.transaction():
            super_conn.execute("INSERT INTO consent.artefact_category VALUES (%s, %s)",
                               (artefact, CODES[16]))


@pytest.mark.parametrize("code", ["loan", "LOAN\n", "LOAN-1", "", "A" * 65])
def test_a_code_outside_the_document_pattern_is_refused(super_conn, code):
    with super_conn.transaction(force_rollback=True):
        with pytest.raises(errors.CheckViolation), super_conn.transaction():
            super_conn.execute("INSERT INTO consent.purpose VALUES (%s, 'x', 30)", (code,))
        with pytest.raises(errors.CheckViolation), super_conn.transaction():
            super_conn.execute(
                "INSERT INTO consent.data_category (category_code, description) VALUES (%s, 'x')",
                (code,))


def test_two_writers_racing_for_the_last_slot_cannot_both_win(seeded):
    # Committed setup, removed in finally: the race needs two transactions.
    setup = psycopg.connect(config.superuser_dsn(), autocommit=True)
    first = psycopg.connect(config.superuser_dsn())
    second = psycopg.connect(config.superuser_dsn())
    principal = None
    try:
        setup.execute("INSERT INTO consent.purpose SELECT unnest(%s::text[]), 'cap test', 30",
                      (CODES,))
        principal = _principal(setup)
        artefact = insert_artefact(setup, principal, CODES[:31])

        first.execute("INSERT INTO consent.artefact_purpose VALUES (%s, %s)",
                      (artefact, CODES[31]))
        outcome = {}

        def add_the_33rd():
            try:
                second.execute("INSERT INTO consent.artefact_purpose VALUES (%s, %s)",
                               (artefact, CODES[32]))
                second.commit()
                outcome["result"] = "committed"
            except errors.CheckViolation:
                second.rollback()
                outcome["result"] = "refused"

        racer = threading.Thread(target=add_the_33rd)
        racer.start()
        time.sleep(1.0)
        assert racer.is_alive(), "the second writer did not wait for the first"
        first.commit()
        racer.join(timeout=10)
        assert outcome == {"result": "refused"}
        assert setup.execute("SELECT count(*) FROM consent.artefact_purpose"
                             " WHERE artefact_id = %s", (artefact,)).fetchone()[0] == 32
    finally:
        for conn in (first, second):
            conn.rollback()
            conn.close()
        if principal:
            setup.execute("DELETE FROM consent.consent_artefact WHERE principal_id = %s",
                          (principal,))
            setup.execute("DELETE FROM consent.data_principal WHERE principal_id = %s",
                          (principal,))
        setup.execute("DELETE FROM consent.purpose WHERE purpose_code = ANY(%s)", (CODES,))
        setup.close()
