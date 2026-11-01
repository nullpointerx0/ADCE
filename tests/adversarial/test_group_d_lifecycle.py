"""Group D: lifecycle, docs/TESTING.md section 2 and TESTING_V2.md section 2."""

import pytest

from tests.helpers import drop_principal, make_lineage, supersede, visible_lineage_rows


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
