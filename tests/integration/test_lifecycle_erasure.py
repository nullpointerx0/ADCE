"""Withdrawal to exclusion to erasure (M4; TESTING.md group D; DECISIONS.md D1, D5).

Artefacts and withdrawals go through real ingestion under the throwaway
Consent Managers of test_ingestion.py; governed rows are added by the
superuser, the only role that may write collected_at. The erasure worker runs
as adce_lifecycle with a test pepper. Sweep tests run inside a transaction
that rolls back, because a real sweep would also erase the seed's own
fixtures, which other tests read.
"""

import hashlib
import hmac
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from adce.db import config
from adce.lifecycle import worker
from tests.integration.test_ingestion import artefact, body, withdrawal

PEPPER = "test-pepper-not-a-secret"


@pytest.fixture
def lineages(world):
    """Ingested artefacts with governed rows; removes any rows left at the end."""
    made = []

    def make(cm="A", handle=None, categories=None, data_life=365, n_txn=4, customer_of=None, **extra):
        doc = artefact(world, cm=cm, dataLifeDays=data_life, **extra)
        if handle:
            doc["consentManager"]["handle"] = doc["principal"]["handle"] = handle
        if categories:
            doc["categories"] = categories
        return doc, n_txn, customer_of

    def ingest(client, spec):
        doc, n_txn, customer_of = spec
        response = client.post("/v1/artefacts", content=body(world["A"].sign(doc)))
        assert response.status_code == 201, response.text
        aid, lineage = response.json()["artefactId"], response.json()["lineageId"]
        with psycopg.connect(config.superuser_dsn()) as su, su.transaction():
            principal = su.execute("SELECT principal_id FROM consent.data_principal WHERE cm_handle = %s",
                                   (doc["principal"]["handle"],)).fetchone()[0]
            collected = datetime.now(UTC) - timedelta(hours=1)
            customer = customer_of
            if customer is None:
                customer = su.execute(
                    "INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id,"
                    " collected_at) VALUES (%s, 'Test Person', '+91-00000-00000', %s, %s, %s)"
                    " RETURNING customer_id", (principal, aid, lineage, collected)).fetchone()[0]
            account = su.execute(
                "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id, lineage_id,"
                " collected_at) VALUES (%s, 'SAVINGS', '2026-01-01', %s, %s, %s) RETURNING account_id",
                (customer, aid, lineage, collected)).fetchone()[0]
            for _ in range(n_txn):
                su.execute("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id,"
                           " lineage_id, collected_at) VALUES (%s, 10.00, %s, 'GROCERY', %s, %s, %s)",
                           (account, collected, aid, lineage, collected))
        made.append(lineage)
        return {"artefact": aid, "lineage": lineage, "customer": customer, "account": account,
                "handle": doc["principal"]["handle"]}

    yield make, ingest
    with psycopg.connect(config.superuser_dsn()) as su, su.transaction():
        for table in ("txn", "loan_application", "account", "customer"):
            su.execute(f"DELETE FROM app.{table} WHERE lineage_id = ANY(%s::uuid[])", (made,))


def visible(purpose, lineage, isolation=None, conn=None):
    own = conn is None
    conn = conn or psycopg.connect(config.app_dsn())
    try:
        with conn.transaction():
            conn.execute(f"SET LOCAL app.purpose = '{purpose}'")
            return conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage,)).fetchone()[0]
    finally:
        if own:
            conn.close()


def withdraw(client, world, target, handle):
    doc = world["A"].sign(withdrawal(world, target["artefact"], handle=handle))
    response = client.post(f"/v1/artefacts/{target['artefact']}/withdraw", content=body(doc))
    assert response.status_code == 202, response.text
    return response.json()


def rows_left(lineage):
    with psycopg.connect(config.superuser_dsn()) as su:
        return {t: su.execute(f"SELECT count(*) FROM app.{t} WHERE lineage_id = %s", (lineage,)).fetchone()[0]
                for t in ("txn", "account", "customer")}


# ---------------------------------------------------------------- D1, D2

def test_d1_withdrawal_excludes_on_the_next_query(client, world, lineages):
    make, ingest = lineages
    target = ingest(client, make())
    assert visible("LOAN_ASSESSMENT", target["lineage"]) == 4
    withdraw(client, world, target, target["handle"])
    assert visible("LOAN_ASSESSMENT", target["lineage"]) == 0  # no delay, no cache to invalidate


def test_d2_repeatable_read_keeps_a_snapshot_from_before_the_withdrawal(client, world, lineages):
    # The documented limitation (DECISIONS.md D7, TESTING.md D2): a REPEATABLE READ
    # transaction whose snapshot predates the withdrawal keeps seeing the rows,
    # because the policy's own lookup reads that snapshot. Asserted, not hidden.
    make, ingest = lineages
    target = ingest(client, make())
    with psycopg.connect(config.app_dsn()) as reader:
        reader.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with reader.transaction():
            reader.execute("SET LOCAL app.purpose = 'LOAN_ASSESSMENT'")
            sql = "SELECT count(*) FROM app.txn WHERE lineage_id = %s"
            before = reader.execute(sql, (target["lineage"],)).fetchone()[0]
            withdraw(client, world, target, target["handle"])
            during = reader.execute(sql, (target["lineage"],)).fetchone()[0]
        assert (before, during) == (4, 4)
        assert visible("LOAN_ASSESSMENT", target["lineage"], conn=reader) == 0  # the next transaction


def test_d2_read_committed_sees_the_withdrawal_within_the_transaction(client, world, lineages):
    make, ingest = lineages
    target = ingest(client, make())
    with psycopg.connect(config.app_dsn()) as reader, reader.transaction():
        reader.execute("SET LOCAL app.purpose = 'LOAN_ASSESSMENT'")
        sql = "SELECT count(*) FROM app.txn WHERE lineage_id = %s"
        before = reader.execute(sql, (target["lineage"],)).fetchone()[0]
        withdraw(client, world, target, target["handle"])
        after = reader.execute(sql, (target["lineage"],)).fetchone()[0]
    assert (before, after) == (4, 0)


# ---------------------------------------------------------------- D5 and the worker

def test_the_worker_refuses_to_erase_without_a_pepper(monkeypatch):
    monkeypatch.delenv("ERASURE_PEPPER", raising=False)
    with pytest.raises(worker.PepperMissing):
        worker.run_once(only=[-1])


def test_d5_erasure_deletes_the_rows_and_pseudonymises_the_handle(client, world, lineages):
    make, ingest = lineages
    target = ingest(client, make())
    task = withdraw(client, world, target, target["handle"])
    done = worker.run_once(pepper=PEPPER, only=[task["erasureTaskId"]])
    assert len(done) == 1 and done[0].rows == {"txn": 4, "loan_application": 0, "account": 1, "customer": 1}
    assert rows_left(target["lineage"]) == {"txn": 0, "account": 0, "customer": 0}  # physically gone
    expected = "erased:" + hmac.new(PEPPER.encode(), target["handle"].encode(), hashlib.sha256).hexdigest()
    with psycopg.connect(config.superuser_dsn()) as su:
        handles = [r[0] for r in su.execute(
            "SELECT p.cm_handle FROM consent.data_principal p JOIN consent.consent_artefact a USING (principal_id)"
            " WHERE a.artefact_id = %s", (target["artefact"],))]
        event = su.execute("SELECT payload FROM consent.consent_event WHERE artefact_id = %s"
                           " AND event_type = 'ERASED'", (target["artefact"],)).fetchone()[0]
        task_row = su.execute("SELECT status::text, rows_erased FROM consent.erasure_task WHERE task_id = %s",
                              (task["erasureTaskId"],)).fetchone()
        pepper_stored = su.execute("SELECT count(*) FROM pg_settings WHERE setting = %s", (PEPPER,)).fetchone()[0]
    assert handles == [expected]
    assert len(event["rowDigests"]["txn"]) == 4 and event["handlePseudonymised"] is True
    assert target["handle"] not in str(event)  # the record holds digests, no plaintext identifier
    assert task_row == ("DONE", 6)
    assert pepper_stored == 0  # SET LOCAL ended with the transaction


def test_erasure_cannot_reach_a_lineage_that_is_still_active(client, world, lineages):
    # Attack D9 through the worker's own path: an erasure task forged for an
    # ACTIVE lineage deletes nothing, because the erasable policy refuses it.
    make, ingest = lineages
    target = ingest(client, make())
    with psycopg.connect(config.superuser_dsn()) as su, su.transaction():
        task = su.execute("INSERT INTO consent.erasure_task (artefact_id, reason, due_at)"
                          " VALUES (%s, 'WITHDRAWAL', clock_timestamp()) RETURNING task_id",
                          (target["artefact"],)).fetchone()[0]
    done = worker.run_once(pepper=PEPPER, only=[task])
    assert done[0].rows == {"txn": 0, "loan_application": 0, "account": 0, "customer": 0}
    assert rows_left(target["lineage"]) == {"txn": 4, "account": 1, "customer": 1}


# ---------------------------------------------------------------- an unclosed graph

def test_an_unclosed_graph_is_erased_children_first_without_error_or_orphans(client, world, lineages):
    # One principal, two lineages: the customer row belongs to L1, and an account
    # with transactions belongs to L2 but references that customer. Erasing L1
    # must keep the customer (L2's account still needs it), raise nothing, and
    # leave no orphan; once L2 is erased too, a sweep removes the customer.
    make, ingest = lineages
    handle = f"ingest-test-graph-{uuid.uuid4().hex[:8]}@cm"
    l1 = ingest(client, make(handle=handle))
    l2 = ingest(client, make(handle=handle, customer_of=l1["customer"]))
    task1 = withdraw(client, world, l1, handle)["erasureTaskId"]
    first = worker.run_once(pepper=PEPPER, only=[task1])
    erased_l1 = next(e for e in first if e.lineage_id == l1["lineage"])
    assert erased_l1.rows["account"] == 1 and erased_l1.rows["txn"] == 4
    assert erased_l1.rows["customer"] == 0 and erased_l1.retained == 1  # kept, not forced
    with psycopg.connect(config.superuser_dsn()) as su:
        orphans = su.execute("SELECT count(*) FROM app.account a WHERE NOT EXISTS"
                             " (SELECT 1 FROM app.customer c WHERE c.customer_id = a.customer_id)").fetchone()[0]
    assert orphans == 0
    assert visible("LOAN_ASSESSMENT", l2["lineage"]) == 4  # the other lineage is untouched
    task2 = withdraw(client, world, l2, handle)["erasureTaskId"]
    worker.run_once(pepper=PEPPER, only=[task2])
    assert rows_left(l2["lineage"]) == {"txn": 0, "account": 0, "customer": 0}
    assert rows_left(l1["lineage"])["customer"] == 1  # still there until a sweep
    with psycopg.connect(config.lifecycle_dsn()) as lc, lc.transaction(force_rollback=True):
        lc.execute("SELECT * FROM consent.lifecycle_sweep()")
        left = lc.execute("SELECT count(*) FROM app.customer WHERE customer_id = %s", (l1["customer"],)).fetchone()
    assert left[0] == 0


# ---------------------------------------------------------------- the sweep

def test_the_sweep_erases_only_what_no_purpose_can_read(client, world, lineages):
    make, ingest = lineages
    live = ingest(client, make())
    with psycopg.connect(config.superuser_dsn()) as su:
        expected = su.execute(
            "SELECT count(*) FROM app.txn t WHERE NOT EXISTS (SELECT 1 FROM consent.consent_artefact a"
            " JOIN consent.artefact_category c ON c.artefact_id = a.artefact_id"
            " WHERE a.lineage_id = t.lineage_id AND a.status = 'ACTIVE' AND clock_timestamp() >= a.consent_start"
            " AND clock_timestamp() < a.consent_expiry AND c.category_code = 'BANK_TRANSACTIONS'"
            " AND t.collected_at + make_interval(days => a.data_life_days) > clock_timestamp())").fetchone()[0]
        total = su.execute("SELECT count(*) FROM app.txn").fetchone()[0]
    with psycopg.connect(config.lifecycle_dsn()) as lc, lc.transaction(force_rollback=True):
        erased, _retained = lc.execute("SELECT * FROM consent.lifecycle_sweep()").fetchone()
    assert erased >= expected > 0  # the seed's withdrawn, expired and past-data-life rows, at least
    with psycopg.connect(config.superuser_dsn()) as su:
        assert su.execute("SELECT count(*) FROM app.txn").fetchone()[0] == total  # rolled back
    assert visible("LOAN_ASSESSMENT", live["lineage"]) == 4
