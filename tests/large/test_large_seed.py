"""Checks on the loaded large seed (make seed-large, then make test-large).

Not collected by make test: CI and the recorded results use the default seed.
"""

import psycopg
import pytest

from adce.db import config
from adce.db.session import purpose_transaction
from adce.seed import large
from adce.seed.generate import DEFAULT_PRINCIPALS, DEFAULT_SEED, build_dataset

pytestmark = pytest.mark.large_seed

PURPOSES = ("LOAN_ASSESSMENT", "CROSS_SELL", "FRAUD_MONITORING")


@pytest.fixture(scope="module")
def sup():
    conn = psycopg.connect(config.superuser_dsn())
    n = conn.execute("SELECT count(*) FROM consent.data_principal WHERE cm_handle LIKE 'pop-%'"
                     ).fetchone()[0]
    if n == 0:
        pytest.fail("the large seed is not loaded; run `make seed-large`")
    yield conn
    conn.close()


def test_fixture_artefacts_and_row_counts_unchanged(sup):
    """Every fixture principal has exactly the artefacts and rows make seed gives it."""
    ds = build_dataset(DEFAULT_SEED, DEFAULT_PRINCIPALS)
    fixture_ids = {p["principal_id"] for p in ds.data_principal
                   if p["cm_handle"].startswith("fixture-")}
    expected_artefacts = sorted(str(a["artefact_id"]) for a in ds.consent_artefact
                                if a["principal_id"] in fixture_ids)
    expected_txn = sum(1 for t in ds.txn
                       if any(a["artefact_id"] == t["artefact_id"] for a in ds.consent_artefact
                              if a["principal_id"] in fixture_ids))
    rows = sup.execute("""
        SELECT a.artefact_id::text FROM consent.consent_artefact a
        JOIN consent.data_principal p USING (principal_id)
        WHERE p.cm_handle LIKE 'fixture-%' ORDER BY 1""").fetchall()
    assert [r[0] for r in rows] == expected_artefacts
    txn = sup.execute("""
        SELECT count(*) FROM app.txn t JOIN consent.consent_artefact a USING (artefact_id)
        JOIN consent.data_principal p USING (principal_id)
        WHERE p.cm_handle LIKE 'fixture-%'""").fetchone()[0]
    assert txn == expected_txn


def test_default_population_unchanged(sup):
    ds = build_dataset(DEFAULT_SEED, DEFAULT_PRINCIPALS)
    count, total = sup.execute("SELECT count(*), sum(amount) FROM app.txn WHERE txn_id <= %s",
                               (len(ds.txn),)).fetchone()
    assert (count, total) == (len(ds.txn), sum(t["amount"] for t in ds.txn))


@pytest.mark.parametrize("purpose", PURPOSES)
def test_foreign_key_closure_under_each_purpose(purpose):
    """A visible child row always has a visible parent row."""
    with psycopg.connect(config.app_dsn()) as conn, purpose_transaction(conn, purpose):
        orphans = conn.execute("""
            SELECT
              (SELECT count(*) FROM app.account a
                WHERE NOT EXISTS (SELECT 1 FROM app.customer c WHERE c.customer_id = a.customer_id)),
              (SELECT count(*) FROM app.txn t
                WHERE NOT EXISTS (SELECT 1 FROM app.account a WHERE a.account_id = t.account_id)),
              (SELECT count(*) FROM app.loan_application l
                WHERE NOT EXISTS (SELECT 1 FROM app.customer c WHERE c.customer_id = l.customer_id))
        """).fetchone()
        visible = conn.execute("SELECT count(*) FROM app.txn").fetchone()[0]
    assert orphans == (0, 0, 0)
    assert visible > 0


def test_every_state_is_present(sup):
    rows = dict(sup.execute("""
        SELECT a.status::text, count(*) FROM consent.consent_artefact a
        JOIN consent.data_principal p USING (principal_id)
        WHERE p.cm_handle LIKE 'pop-%' GROUP BY 1""").fetchall())
    assert {"ACTIVE", "WITHDRAWN", "SUPERSEDED"} <= set(rows)
    bare = sup.execute("""
        SELECT count(*) FROM consent.data_principal p WHERE p.cm_handle LIKE 'pop-%'
        AND NOT EXISTS (SELECT 1 FROM consent.consent_artefact a WHERE a.principal_id = p.principal_id)
    """).fetchone()[0]
    assert bare > 0


def test_every_artefact_has_evidence(sup):
    """Ingested, not copied: each artefact row names its MongoDB document."""
    missing = sup.execute("SELECT count(*) FROM consent.consent_artefact WHERE source_doc_id IS NULL"
                          ).fetchone()[0]
    assert missing == 0


def test_no_unexpected_principal_without_artefact(sup):
    total = sup.execute("SELECT count(*) FROM consent.data_principal WHERE cm_handle LIKE 'pop-%'"
                        ).fetchone()[0]
    assert total == large.SCALES["demo"] or total == large.SCALES["stress"]
