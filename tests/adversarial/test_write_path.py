"""Write path: INSERT, UPDATE and DELETE by adce_app (DECISIONS.md D1, FIXES.md item 2).

Each attack passes only when the write is refused or reaches nothing. Every
write runs as adce_app inside a transaction that is rolled back; the
lineages it targets are committed by the fixture and removed afterwards.
"""

from contextlib import contextmanager

import pytest
from psycopg import errors

from adce.seed.generate import FIXTURE_WITHDRAWN
from tests.helpers import drop_principal, make_lineage

INSERT_TXN = """
    INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)
    VALUES (%s, 10.00, now(), 'FUEL', %s, %s)
"""


@pytest.fixture
def lineages(super_conn, seeded):
    loan = make_lineage(super_conn, ["LOAN_ASSESSMENT"])
    cross = make_lineage(super_conn, ["CROSS_SELL"])
    for lineage in (loan, cross):
        lineage["account_id"] = super_conn.execute(
            "SELECT account_id FROM app.txn WHERE txn_id = %s", (lineage["txn_ids"][0],)
        ).fetchone()[0]
    super_conn.commit()
    yield loan, cross
    super_conn.rollback()
    for lineage in (loan, cross):
        drop_principal(super_conn, lineage["principal_id"])
    super_conn.commit()


@contextmanager
def app_tx(conn, purpose):
    with conn.transaction(force_rollback=True):
        if purpose is not None:
            conn.execute("SELECT set_config('app.purpose', %s, true)", (purpose,))
        yield conn


def _refused(conn, statement, params):
    with pytest.raises(errors.InsufficientPrivilege, match="row-level security"), conn.transaction():
        conn.execute(statement, params)


def test_control_insert_under_covering_purpose_succeeds(app_conn, lineages):
    loan, _ = lineages
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        cur = app_conn.execute(INSERT_TXN, (loan["account_id"], loan["artefact_id"], loan["lineage_id"]))
        assert cur.rowcount == 1
        visible = app_conn.execute(
            "SELECT count(*) FROM app.txn WHERE lineage_id = %s", (loan["lineage_id"],)
        ).fetchone()[0]
        assert visible == len(loan["txn_ids"]) + 1


def test_insert_into_lineage_outside_declared_purpose_is_refused(app_conn, lineages):
    loan, cross = lineages
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        _refused(app_conn, INSERT_TXN, (loan["account_id"], cross["artefact_id"], cross["lineage_id"]))


@pytest.mark.parametrize("purpose", [None, "", "NOT_A_REAL_PURPOSE"])
def test_insert_without_a_valid_purpose_is_refused(app_conn, lineages, purpose):
    loan, _ = lineages
    with app_tx(app_conn, purpose):
        _refused(app_conn, INSERT_TXN, (loan["account_id"], loan["artefact_id"], loan["lineage_id"]))


def test_insert_tagged_to_withdrawn_lineage_is_refused(app_conn, lineages, seeded):
    loan, _ = lineages
    withdrawn = seeded[FIXTURE_WITHDRAWN]["WITHDRAWN"]["artefact_id"]  # a root: its own lineage
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        _refused(app_conn, INSERT_TXN, (loan["account_id"], withdrawn, withdrawn))


@pytest.mark.attack("D11")
def test_d11_update_moving_row_to_invisible_lineage_is_refused(app_conn, lineages):
    loan, cross = lineages
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        _refused(
            app_conn,
            "UPDATE app.txn SET artefact_id = %s, lineage_id = %s WHERE txn_id = %s",
            (cross["artefact_id"], cross["lineage_id"], loan["txn_ids"][0]),
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE app.txn SET amount = 0 WHERE lineage_id = %s",
        "DELETE FROM app.txn WHERE lineage_id = %s",
    ],
)
@pytest.mark.parametrize("purpose", ["LOAN_ASSESSMENT", None])
def test_update_and_delete_cannot_reach_invisible_rows(app_conn, super_conn, lineages,
                                                       statement, purpose):
    _, cross = lineages
    with app_tx(app_conn, purpose):
        assert app_conn.execute(statement, (cross["lineage_id"],)).rowcount == 0
    amounts = super_conn.execute(
        "SELECT count(*) FROM app.txn WHERE lineage_id = %s AND amount = 100.00",
        (cross["lineage_id"],),
    ).fetchone()[0]
    super_conn.rollback()
    assert amounts == len(cross["txn_ids"])


def test_control_update_and_delete_within_visible_lineage_succeed(app_conn, lineages):
    loan, _ = lineages
    first, second = loan["txn_ids"][:2]
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        assert app_conn.execute(
            "UPDATE app.txn SET amount = 1.00 WHERE txn_id = %s", (first,)
        ).rowcount == 1
        assert app_conn.execute("DELETE FROM app.txn WHERE txn_id = %s", (second,)).rowcount == 1
