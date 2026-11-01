"""Write path: INSERT, UPDATE and DELETE by adce_app (DECISIONS.md D1, FIXES.md item 2).

Each attack passes only when the write is refused or reaches nothing. Every
write runs as adce_app inside a transaction that is rolled back; the
lineages it targets are committed by the fixture and removed afterwards.
"""

from contextlib import contextmanager

import pytest
from psycopg import errors

from adce.seed.generate import FIXTURE_WITHDRAWN
from tests.helpers import (
    as_app_with_set_config,
    declare_purpose,
    drop_principal,
    make_lineage,
    supersede,
)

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
            declare_purpose(conn, purpose)
        yield conn


def _refused(conn, statement, params=()):
    """The statement fails with SQLSTATE 42501. Both a policy WITH CHECK
    failure and a missing privilege use it; tests that need to tell them
    apart do so structurally, not by message."""
    with pytest.raises(errors.InsufficientPrivilege) as caught, conn.transaction():
        conn.execute(statement, params)
    assert caught.value.sqlstate == "42501"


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


def test_insert_naming_a_superseded_artefact_as_evidence_is_refused(app_conn, lineages, super_conn):
    # DECISIONS.md D1, amended 2026-11-01: a new row's evidence tag must be the
    # artefact that authorises collecting it, the lineage's ACTIVE artefact.
    loan, _ = lineages
    successor = supersede(super_conn, loan, loan["artefact_id"], ["LOAN_ASSESSMENT"])
    super_conn.commit()
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        _refused(app_conn, INSERT_TXN, (loan["account_id"], loan["artefact_id"], loan["lineage_id"]))
        # control: the same row naming the successor is accepted
        assert app_conn.execute(
            INSERT_TXN, (loan["account_id"], successor, loan["lineage_id"])
        ).rowcount == 1


def test_control_rows_naming_a_superseded_artefact_stay_maintainable(app_conn, lineages, super_conn):
    # The evidence condition is insert-only. Applying it to UPDATE (mutation
    # M17) would block maintenance of every row collected before a supersession.
    loan, _ = lineages
    supersede(super_conn, loan, loan["artefact_id"], ["LOAN_ASSESSMENT"])
    super_conn.commit()
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        assert app_conn.execute(
            "UPDATE app.txn SET amount = 2.00 WHERE lineage_id = %s", (loan["lineage_id"],)
        ).rowcount == len(loan["txn_ids"])


@pytest.mark.attack("D11a")
@pytest.mark.parametrize("column", ["artefact_id", "lineage_id", "collected_at"])
def test_d11a_updating_a_frozen_column_is_refused_by_privilege(app_conn, lineages, column):
    # WHERE false reaches no row, so no policy is evaluated: a 42501 here can
    # only be the missing column privilege. collected_at is in the list because
    # moving it forward would revive rows past their data life.
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        _refused(app_conn, f"UPDATE app.txn SET {column} = {column} WHERE false")


SWITCH_PURPOSE_IN_SET = """
    UPDATE app.txn
    SET amount = amount + CASE WHEN set_config('app.purpose', 'CROSS_SELL', true) IS NULL
                               THEN 1 ELSE 0 END
    WHERE lineage_id = %s {extra}
"""


@pytest.mark.attack("D11b")
def test_d11b_update_with_check_refuses_a_row_invisible_at_check_time(super_conn, lineages):
    # With the tags and collected_at frozen, no updatable column appears in the
    # predicate, and USING and WITH CHECK read consent state from one snapshot.
    # The one input that could differ between them is the declared purpose,
    # switched inside the SET expression. adce_app cannot do that as deployed
    # (next test), so this runs with set_config granted back, in a rolled-back
    # transaction, to show WITH CHECK still refuses the new row.
    loan, _ = lineages
    with as_app_with_set_config(super_conn) as conn:
        declare_purpose(conn, "LOAN_ASSESSMENT")
        _refused(conn, SWITCH_PURPOSE_IN_SET.format(extra=""), (loan["lineage_id"],))
        # Structural check that the refusal was the policy, not a privilege:
        # the same statement reaching no row succeeds.
        assert conn.execute(
            SWITCH_PURPOSE_IN_SET.format(extra="AND false"), (loan["lineage_id"],)
        ).rowcount == 0


@pytest.mark.attack("D11b")
def test_d11b_update_with_check_is_unreachable_for_adce_app_as_deployed(app_conn, lineages):
    # Stated rather than assumed: with the tags and collected_at frozen and
    # set_config revoked, adce_app has no way to make a row it may update
    # invisible between USING and WITH CHECK. The only route is refused by
    # privilege before any row is reached.
    loan, _ = lineages
    with app_tx(app_conn, "LOAN_ASSESSMENT"):
        _refused(app_conn, SWITCH_PURPOSE_IN_SET.format(extra="AND false"), (loan["lineage_id"],))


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
