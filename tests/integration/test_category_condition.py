"""Condition 6, the category condition, against fixture F6 (FIXES.md item 5).

F6 is an ACTIVE, in-window artefact under LOAN_ASSESSMENT whose category set
omits LOAN_DETAILS, with rows in all four governed tables. Before item 5 every
seeded artefact covered every category, so nothing could tell a policy with
the category conjunct from one without it.

The erasable predicate is derived from the read predicate, so it inherits the
condition: F6's loan rows, which no purpose can read, are erasable by
adce_lifecycle, and its other rows are not.
"""

import psycopg
import pytest
from psycopg import errors

from adce.db import config
from adce.seed.generate import FIXTURE_NO_LOAN_DETAILS
from tests.helpers import declare_purpose

TABLES = ["customer", "account", "txn", "loan_application"]
ERASE_ORDER = ["txn", "loan_application", "account", "customer"]


@pytest.fixture(scope="module")
def f6(seeded):
    """F6's lineage and, per table, its row count as the superuser sees it."""
    with psycopg.connect(config.superuser_dsn()) as conn:
        lineage = conn.execute(
            "SELECT a.lineage_id FROM consent.consent_artefact a"
            " JOIN consent.data_principal p USING (principal_id) WHERE p.cm_handle = %s",
            (FIXTURE_NO_LOAN_DETAILS,),
        ).fetchone()[0]
        counts = {
            t: conn.execute(f"SELECT count(*) FROM app.{t} WHERE lineage_id = %s",
                            (lineage,)).fetchone()[0]
            for t in TABLES
        }
    # Non-vacuity: F6 must hold rows in every table, loans included.
    assert all(counts.values()), counts
    return {"lineage_id": lineage, "counts": counts}


def _visible(conn, table, lineage, purpose="LOAN_ASSESSMENT"):
    with conn.transaction():
        declare_purpose(conn, purpose)
        return conn.execute(f"SELECT count(*) FROM app.{table} WHERE lineage_id = %s",
                            (lineage,)).fetchone()[0]


def test_f6_loan_rows_are_invisible_under_the_artefacts_purpose(app_conn, f6):
    assert _visible(app_conn, "loan_application", f6["lineage_id"]) == 0


@pytest.mark.parametrize("table", ["customer", "account", "txn"])
def test_f6_rows_in_covered_categories_are_visible(app_conn, f6, table):
    assert _visible(app_conn, table, f6["lineage_id"]) == f6["counts"][table]


def test_f6_loan_rows_cannot_be_inserted_either(app_conn, f6):
    # The create predicate carries the condition too: a new loan row tagged
    # to F6 is refused, not merely hidden afterwards.
    with app_conn.transaction(force_rollback=True):
        declare_purpose(app_conn, "LOAN_ASSESSMENT")
        customer_id = app_conn.execute(
            "SELECT customer_id FROM app.customer WHERE lineage_id = %s", (f6["lineage_id"],)
        ).fetchone()[0]
        with pytest.raises(errors.InsufficientPrivilege), app_conn.transaction():
            app_conn.execute(
                """
                INSERT INTO app.loan_application
                  (customer_id, amount_requested, status, artefact_id, lineage_id)
                VALUES (%s, 100000.00, 'SUBMITTED', %s, %s)
                """,
                (customer_id, f6["lineage_id"], f6["lineage_id"]),
            )


def test_lifecycle_may_erase_exactly_f6s_uncovered_rows(lifecycle_conn, f6):
    # Behaviour that follows from erasable being derived: rows in a category
    # the artefact does not cover are readable by no purpose, so they are
    # erasable. Rolled back.
    erased = {}
    with lifecycle_conn.transaction(force_rollback=True):
        for table in ERASE_ORDER:
            erased[table] = lifecycle_conn.execute(
                f"DELETE FROM app.{table} WHERE lineage_id = %s", (f6["lineage_id"],)
            ).rowcount
    assert erased == {"txn": 0, "loan_application": f6["counts"]["loan_application"],
                      "account": 0, "customer": 0}


UNCOVERED = """
    SELECT tc.table_name, count(*)
    FROM consent.table_category tc
    CROSS JOIN LATERAL (
      SELECT lineage_id FROM app.customer WHERE tc.table_name = 'customer'
      UNION ALL SELECT lineage_id FROM app.account WHERE tc.table_name = 'account'
      UNION ALL SELECT lineage_id FROM app.txn WHERE tc.table_name = 'txn'
      UNION ALL SELECT lineage_id FROM app.loan_application
                WHERE tc.table_name = 'loan_application'
    ) r
    JOIN consent.consent_artefact a
      ON a.lineage_id = r.lineage_id AND a.status = 'ACTIVE'
     AND clock_timestamp() >= a.consent_start AND clock_timestamp() < a.consent_expiry
    WHERE tc.schema_name = 'app'
      AND NOT EXISTS (SELECT 1 FROM consent.artefact_category ac
                      WHERE ac.artefact_id = a.artefact_id AND ac.category_code = tc.category_code)
    GROUP BY 1
"""


def test_only_f6s_loan_rows_are_uncovered_in_the_seed(f6):
    # Before the seed was fixed, 81 of 160 customers, 163 of 330 accounts and
    # 45 of 80 loan applications under live artefacts were uncovered, readable
    # by no purpose and so erasable by the lifecycle sweep.
    with psycopg.connect(config.superuser_dsn()) as conn:
        uncovered = dict(conn.execute(UNCOVERED).fetchall())
    assert uncovered == {"loan_application": f6["counts"]["loan_application"]}
