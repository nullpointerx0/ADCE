"""The seeded fixture set read through the reference policies.

The PRD reference scenario: the loan service reads under LOAN_ASSESSMENT and
sees the data; a marketing read under CROSS_SELL sees nothing; withdrawn,
expired and past-data-life data is invisible under every purpose.
"""

import pytest

from adce.seed.generate import (
    FIXTURE_ACTIVE,
    FIXTURE_EXPIRED,
    FIXTURE_PAST_DATA_LIFE,
    FIXTURE_SUPERSEDED,
    FIXTURE_WITHDRAWN,
    PURPOSES,
)
from tests.helpers import visible_txn_rows

ALL_PURPOSES = [code for code, _, _ in PURPOSES]


def test_active_artefact_visible_under_its_purpose(app_conn, seeded):
    active = seeded[FIXTURE_ACTIVE]["ACTIVE"]
    assert active["txn_rows"] > 0
    assert visible_txn_rows(app_conn, "LOAN_ASSESSMENT", active["artefact_id"]) == active[
        "txn_rows"
    ]


@pytest.mark.parametrize("purpose", ["CROSS_SELL", "FRAUD_MONITORING"])
def test_active_artefact_invisible_under_other_purposes(app_conn, seeded, purpose):
    active = seeded[FIXTURE_ACTIVE]["ACTIVE"]
    assert visible_txn_rows(app_conn, purpose, active["artefact_id"]) == 0


@pytest.mark.parametrize(
    "handle,status",
    [
        (FIXTURE_WITHDRAWN, "WITHDRAWN"),
        # status still ACTIVE: excluded by the time predicate, before any sweep
        (FIXTURE_EXPIRED, "ACTIVE"),
        (FIXTURE_PAST_DATA_LIFE, "ACTIVE"),
    ],
)
@pytest.mark.parametrize("purpose", ALL_PURPOSES)
def test_lapsed_artefacts_invisible_under_every_purpose(app_conn, seeded, handle, status, purpose):
    fixture = seeded[handle][status]
    assert fixture["txn_rows"] > 0
    assert visible_txn_rows(app_conn, purpose, fixture["artefact_id"]) == 0


def test_superseded_artefact_rows_invisible_successor_rows_visible(app_conn, seeded):
    pair = seeded[FIXTURE_SUPERSEDED]
    old, new = pair["SUPERSEDED"], pair["ACTIVE"]
    assert old["txn_rows"] > 0 and new["txn_rows"] > 0

    # The old artefact granted CROSS_SELL; once superseded it grants nothing.
    for purpose in ALL_PURPOSES:
        assert visible_txn_rows(app_conn, purpose, old["artefact_id"]) == 0
    assert visible_txn_rows(app_conn, "LOAN_ASSESSMENT", new["artefact_id"]) == new["txn_rows"]
    assert visible_txn_rows(app_conn, "CROSS_SELL", new["artefact_id"]) == 0
