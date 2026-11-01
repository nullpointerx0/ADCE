"""Lineage key mechanics, DECISIONS.md D4: derived, immutable, one ACTIVE per
lineage, and consistent between a governed row's evidence and enforcement tags.

Each test runs in a rolled-back superuser transaction.
"""

import uuid

import pytest
from psycopg import errors

from tests.helpers import insert_artefact, make_lineage, supersede


@pytest.fixture
def tx(super_conn, seeded):
    with super_conn.transaction(force_rollback=True):
        yield super_conn


def _lineage_of(conn, artefact_id):
    return conn.execute(
        "SELECT lineage_id FROM consent.consent_artefact WHERE artefact_id = %s", (artefact_id,)
    ).fetchone()[0]


def test_root_artefact_is_its_own_lineage(tx):
    lineage = make_lineage(tx, ["LOAN_ASSESSMENT"])
    assert _lineage_of(tx, lineage["artefact_id"]) == lineage["artefact_id"]


def test_successor_inherits_lineage_through_a_chain(tx):
    lineage = make_lineage(tx, ["LOAN_ASSESSMENT", "CROSS_SELL"])
    second = supersede(tx, lineage, lineage["artefact_id"], ["LOAN_ASSESSMENT", "CROSS_SELL"])
    third = supersede(tx, lineage, second, ["LOAN_ASSESSMENT"])
    assert _lineage_of(tx, second) == lineage["artefact_id"]
    assert _lineage_of(tx, third) == lineage["artefact_id"]


def test_root_with_foreign_lineage_is_rejected(tx):
    lineage = make_lineage(tx, ["LOAN_ASSESSMENT"])
    with pytest.raises(errors.CheckViolation), tx.transaction():
        insert_artefact(tx, lineage["principal_id"], ["LOAN_ASSESSMENT"], lineage_id=uuid.uuid4())


def test_successor_with_wrong_lineage_is_rejected(tx):
    lineage = make_lineage(tx, ["LOAN_ASSESSMENT"])
    tx.execute(
        "UPDATE consent.consent_artefact SET status = 'SUPERSEDED' WHERE artefact_id = %s",
        (lineage["artefact_id"],),
    )
    with pytest.raises(errors.CheckViolation), tx.transaction():
        insert_artefact(tx, lineage["principal_id"], ["LOAN_ASSESSMENT"],
                        supersedes=lineage["artefact_id"], lineage_id=uuid.uuid4())


@pytest.mark.parametrize("column", ["lineage_id", "supersedes_id"])
def test_lineage_and_supersedes_are_immutable(tx, column):
    lineage = make_lineage(tx, ["LOAN_ASSESSMENT"])
    other = make_lineage(tx, ["LOAN_ASSESSMENT"])
    with pytest.raises(errors.CheckViolation), tx.transaction():
        tx.execute(
            f"UPDATE consent.consent_artefact SET {column} = %s WHERE artefact_id = %s",
            (other["artefact_id"], lineage["artefact_id"]),
        )


def test_two_active_artefacts_in_one_lineage_are_rejected(tx):
    # TESTING_V2 mutation A6: inserted directly, without superseding first.
    lineage = make_lineage(tx, ["LOAN_ASSESSMENT"])
    with pytest.raises(errors.UniqueViolation), tx.transaction():
        insert_artefact(tx, lineage["principal_id"], ["LOAN_ASSESSMENT"],
                        supersedes=lineage["artefact_id"])


def test_governed_row_tags_must_agree(tx):
    # Evidence tag from one lineage, enforcement tag from another.
    lineage = make_lineage(tx, ["LOAN_ASSESSMENT"])
    other = make_lineage(tx, ["CROSS_SELL"])
    account_id = tx.execute(
        "SELECT account_id FROM app.txn WHERE txn_id = %s", (lineage["txn_ids"][0],)
    ).fetchone()[0]
    with pytest.raises(errors.ForeignKeyViolation), tx.transaction():
        tx.execute(
            """
            INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,
                                 artefact_id, lineage_id)
            VALUES (%s, 1.00, now(), 'FUEL', %s, %s)
            """,
            (account_id, lineage["artefact_id"], other["lineage_id"]),
        )
