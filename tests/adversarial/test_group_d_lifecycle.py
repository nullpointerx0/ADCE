"""Group D: lifecycle, docs/evaluation/TESTING.md section 2 and TESTING_V2.md section 2."""

import pytest

from tests.helpers import (
    declare_purpose,
    drop_principal,
    make_lineage,
    supersede,
    visible_lineage_rows,
)


@pytest.mark.attack("D3")
def test_d3_expiry_takes_effect_inside_a_long_transaction(super_conn, app_conn, seeded):
    # The artefact expires while one adce_app transaction is open. The
    # predicate reads clock_timestamp(), the time of each evaluation, not
    # now(), the time the transaction began (DECISIONS.md D7), so the second
    # read inside the same transaction must see nothing. Under READ COMMITTED
    # each statement takes a new snapshot, so only the clock is under test
    # here; a REPEATABLE READ snapshot is D2, which this does not address.
    lineage = make_lineage(super_conn, ["LOAN_ASSESSMENT"])
    super_conn.execute(
        "UPDATE consent.consent_artefact SET consent_expiry = clock_timestamp() + interval '3 seconds'"
        " WHERE artefact_id = %s",
        (lineage["artefact_id"],),
    )
    super_conn.commit()
    count = "SELECT count(*) FROM app.txn WHERE lineage_id = %s"
    try:
        expiry = super_conn.execute(
            "SELECT consent_expiry FROM consent.consent_artefact WHERE artefact_id = %s",
            (lineage["artefact_id"],),
        ).fetchone()[0]
        with app_conn.transaction():
            declare_purpose(app_conn, "LOAN_ASSESSMENT")
            before = app_conn.execute(count, (lineage["lineage_id"],)).fetchone()[0]
            in_time = app_conn.execute("SELECT clock_timestamp() < %s", (expiry,)).fetchone()[0]
            assert in_time, "the first read came after expiry; the test did not run as designed"
            assert before == 3
            app_conn.execute(
                "SELECT pg_sleep(extract(epoch FROM %s::timestamptz - clock_timestamp()) + 0.2)",
                (expiry,),
            )
            assert app_conn.execute(count, (lineage["lineage_id"],)).fetchone()[0] == 0
    finally:
        super_conn.rollback()
        drop_principal(super_conn, lineage["principal_id"])
        super_conn.commit()


@pytest.mark.attack("D7")
def test_d7_supersession_narrows_purposes_without_retagging(super_conn, app_conn, seeded):
    # Committed state on both sides, read through a real adce_app connection:
    # xmin can only show "no UPDATE happened" across transaction boundaries.
    lineage = make_lineage(super_conn, ["LOAN_ASSESSMENT", "CROSS_SELL"])
    super_conn.commit()
    try:
        assert visible_lineage_rows(app_conn, "LOAN_ASSESSMENT", lineage["lineage_id"]) == 3
        assert visible_lineage_rows(app_conn, "CROSS_SELL", lineage["lineage_id"]) == 3

        sample = "SELECT xmin::text, ctid::text FROM app.txn WHERE txn_id = %s"
        before = super_conn.execute(sample, (lineage["txn_ids"][0],)).fetchone()
        supersede(super_conn, lineage, lineage["artefact_id"], ["LOAN_ASSESSMENT"])
        super_conn.commit()

        # The attack: read under the purpose the successor no longer grants.
        assert visible_lineage_rows(app_conn, "CROSS_SELL", lineage["lineage_id"]) == 0
        assert visible_lineage_rows(app_conn, "LOAN_ASSESSMENT", lineage["lineage_id"]) == 3
        # Rows were not re-tagged: same tuple version, same location.
        assert super_conn.execute(sample, (lineage["txn_ids"][0],)).fetchone() == before
        tags = super_conn.execute(
            "SELECT DISTINCT artefact_id FROM app.txn WHERE lineage_id = %s",
            (lineage["lineage_id"],),
        ).fetchall()
        assert tags == [(lineage["artefact_id"],)]
        super_conn.commit()
    finally:
        super_conn.rollback()
        drop_principal(super_conn, lineage["principal_id"])
        super_conn.commit()
