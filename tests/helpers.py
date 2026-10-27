"""Helpers shared by adversarial and integration tests."""

import psycopg


def visible_txn_rows(conn: psycopg.Connection, purpose: str | None, artefact_id=None) -> int:
    """Count app.txn rows visible in one transaction under ``purpose``.

    ``purpose=None`` declares nothing. Uses set_config directly rather than
    the session helper so attacks can send values the helper would refuse.
    """
    with conn.transaction():
        if purpose is not None:
            conn.execute("SELECT set_config('app.purpose', %s, true)", (purpose,))
        if artefact_id is None:
            return conn.execute("SELECT count(*) FROM app.txn").fetchone()[0]
        return conn.execute(
            "SELECT count(*) FROM app.txn WHERE artefact_id = %s", (artefact_id,)
        ).fetchone()[0]
