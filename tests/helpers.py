"""Helpers shared by adversarial and integration tests."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg

from adce.db.session import set_local_purpose
from adce.seed.generate import CATEGORIES


def declare_purpose(conn: psycopg.Connection, value: str) -> None:
    """SET LOCAL the purpose without the session helper's validation, so
    attacks can send values the helper would refuse. Same quoting as the helper."""
    set_local_purpose(conn, value)


@contextmanager
def as_app_with_set_config(super_conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    """Act as adce_app with set_config granted back, in a transaction that is
    rolled back. adce_app cannot call set_config (TESTING.md A5b); this exists to
    test what the policies would do if it could, so a WITH CHECK or an
    evaluation-order property stays tested and does not depend only on the
    function being unavailable."""
    with super_conn.transaction(force_rollback=True):
        super_conn.execute(
            "GRANT EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) TO adce_app"
        )
        super_conn.execute("SET LOCAL ROLE adce_app")
        yield super_conn


def visible_txn_rows(conn: psycopg.Connection, purpose: str | None, artefact_id=None) -> int:
    """Count app.txn rows visible in one transaction under ``purpose``.

    ``purpose=None`` declares nothing. Uses ``declare_purpose`` rather than the
    session helper so attacks can send values the helper would refuse.
    """
    with conn.transaction():
        if purpose is not None:
            declare_purpose(conn, purpose)
        if artefact_id is None:
            return conn.execute("SELECT count(*) FROM app.txn").fetchone()[0]
        return conn.execute(
            "SELECT count(*) FROM app.txn WHERE artefact_id = %s", (artefact_id,)
        ).fetchone()[0]


def visible_lineage_rows(conn: psycopg.Connection, purpose: str, lineage_id) -> int:
    """Count app.txn rows of one lineage visible in one transaction under ``purpose``."""
    with conn.transaction():
        declare_purpose(conn, purpose)
        return conn.execute(
            "SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage_id,)
        ).fetchone()[0]


def insert_artefact(conn: psycopg.Connection, principal_id, purposes, *, supersedes=None,
                    lineage_id=None, status="ACTIVE", categories=CATEGORIES):
    """Insert an in-window artefact directly. Superuser only: ingestion is not built yet.

    ``lineage_id=None`` leaves it to the lineage trigger. ``categories``
    defaults to all four, so only tests about the category condition need to
    think about it.
    """
    artefact_id = uuid.uuid4()
    conn.execute(
        """
        INSERT INTO consent.consent_artefact
          (artefact_id, principal_id, fiduciary_id, cm_id, consent_start, consent_expiry,
           data_life_days, status, supersedes_id, lineage_id, source_doc_id, content_digest)
        SELECT %s, %s, (SELECT fiduciary_id FROM consent.data_fiduciary LIMIT 1),
               (SELECT cm_id FROM consent.consent_manager LIMIT 1),
               now() - interval '30 days', now() + interval '365 days',
               3650, %s, %s, %s, 'test:' || %s, repeat('0', 64)
        """,
        (artefact_id, principal_id, status, supersedes, lineage_id, str(artefact_id)),
    )
    for code in purposes:
        conn.execute(
            "INSERT INTO consent.artefact_purpose VALUES (%s, %s)", (artefact_id, code)
        )
    for code in categories:
        conn.execute(
            "INSERT INTO consent.artefact_category VALUES (%s, %s)", (artefact_id, code)
        )
    return artefact_id


def make_lineage(conn: psycopg.Connection, purposes, txn_rows: int = 3) -> dict:
    """A fresh principal with one root artefact and governed rows tagged to it."""
    principal_id = uuid.uuid4()
    conn.execute(
        "INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)",
        (principal_id, f"test-{principal_id}@testcm"),
    )
    artefact_id = insert_artefact(conn, principal_id, purposes)
    tag = (artefact_id, artefact_id)
    customer_id = conn.execute(
        """
        INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id)
        VALUES (%s, 'Test Principal', '+91-00000-00000', %s, %s) RETURNING customer_id
        """,
        (principal_id, *tag),
    ).fetchone()[0]
    account_id = conn.execute(
        """
        INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id, lineage_id)
        VALUES (%s, 'SAVINGS', current_date, %s, %s) RETURNING account_id
        """,
        (customer_id, *tag),
    ).fetchone()[0]
    txn_ids = [
        conn.execute(
            """
            INSERT INTO app.txn (account_id, amount, txn_time, merchant_category,
                                 artefact_id, lineage_id)
            VALUES (%s, 100.00, now(), 'GROCERY', %s, %s) RETURNING txn_id
            """,
            (account_id, *tag),
        ).fetchone()[0]
        for _ in range(txn_rows)
    ]
    return {"principal_id": principal_id, "artefact_id": artefact_id,
            "lineage_id": artefact_id, "txn_ids": txn_ids}


def supersede(conn: psycopg.Connection, lineage: dict, old_artefact_id, purposes):
    """Mark ``old_artefact_id`` SUPERSEDED and insert its successor."""
    conn.execute(
        "UPDATE consent.consent_artefact SET status = 'SUPERSEDED' WHERE artefact_id = %s",
        (old_artefact_id,),
    )
    return insert_artefact(conn, lineage["principal_id"], purposes, supersedes=old_artefact_id)


def drop_principal(conn: psycopg.Connection, principal_id) -> None:
    """Remove everything ``make_lineage`` created. Superuser only."""
    conn.execute(
        """
        DELETE FROM app.txn WHERE account_id IN (
          SELECT a.account_id FROM app.account a JOIN app.customer c USING (customer_id)
          WHERE c.principal_id = %(p)s)
        """,
        {"p": principal_id},
    )
    conn.execute(
        "DELETE FROM app.account WHERE customer_id IN"
        " (SELECT customer_id FROM app.customer WHERE principal_id = %s)",
        (principal_id,),
    )
    conn.execute("DELETE FROM app.customer WHERE principal_id = %s", (principal_id,))
    conn.execute(
        "DELETE FROM consent.withdrawal_fence WHERE artefact_id IN"
        " (SELECT artefact_id FROM consent.consent_artefact WHERE principal_id = %s)",
        (principal_id,),
    )
    # successors before the artefacts they supersede
    conn.execute(
        "DELETE FROM consent.consent_artefact"
        " WHERE principal_id = %s AND supersedes_id IS NOT NULL",
        (principal_id,),
    )
    conn.execute("DELETE FROM consent.consent_artefact WHERE principal_id = %s", (principal_id,))
    conn.execute("DELETE FROM consent.data_principal WHERE principal_id = %s", (principal_id,))
