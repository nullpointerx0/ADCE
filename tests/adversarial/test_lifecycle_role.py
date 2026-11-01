"""adce_lifecycle: erases rows no purpose can read, and nothing else
(DECISIONS.md D1, FIXES.md item 3).

Each test is an attack and passes only when the attack obtains nothing.
"""

import pytest
from psycopg import errors

from adce.seed.generate import (
    FIXTURE_ACTIVE,
    FIXTURE_EXPIRED,
    FIXTURE_PAST_DATA_LIFE,
    FIXTURE_SUPERSEDED,
    FIXTURE_WITHDRAWN,
)
from tests.adversarial.test_invariants import LIFECYCLE_READABLE
from tests.helpers import drop_principal, make_lineage

KEYS = {"customer": "customer_id", "account": "account_id", "txn": "txn_id",
        "loan_application": "application_id"}
# Children before parents, so a lineage can be erased under NO ACTION keys.
ERASE_ORDER = ["txn", "loan_application", "account", "customer"]


def _purposes(conn):
    return [r[0] for r in conn.execute("SELECT purpose_code FROM consent.purpose").fetchall()]


def _ids(conn, table, purpose=None, lineage=None):
    key = KEYS[table]
    with conn.transaction():
        if purpose is not None:
            conn.execute("SELECT set_config('app.purpose', %s, true)", (purpose,))
        where = "" if lineage is None else " WHERE lineage_id = %s"
        rows = conn.execute(f"SELECT {key} FROM app.{table}{where}",
                            () if lineage is None else (lineage,)).fetchall()
    return {r[0] for r in rows}


def _lineage_of(seeded, handle, status):
    # every seeded fixture artefact is a root, or the root of the superseded pair
    return seeded[handle][status]["artefact_id"]


@pytest.mark.parametrize("table", sorted(KEYS))
def test_lifecycle_sees_no_row_any_purpose_can_see(lifecycle_conn, app_conn, seeded, table):
    # Run as an intersection of the two row sets, not as two counts, and
    # require both sets non-empty, so the test cannot pass on empty data.
    erasable = _ids(lifecycle_conn, table)
    readable = set().union(*(_ids(app_conn, table, p) for p in _purposes(app_conn)))
    assert erasable and readable
    assert erasable & readable == set(), "rows visible both to a purpose and to adce_lifecycle"

    # Every fixture state lands on the expected side.
    sides = {
        FIXTURE_ACTIVE: ("ACTIVE", readable),
        FIXTURE_SUPERSEDED: ("SUPERSEDED", readable),
        FIXTURE_WITHDRAWN: ("WITHDRAWN", erasable),
        FIXTURE_EXPIRED: ("ACTIVE", erasable),
        FIXTURE_PAST_DATA_LIFE: ("ACTIVE", erasable),
    }
    for handle, (status, side) in sides.items():
        lineage = _lineage_of(seeded, handle, status)
        rows = _ids(lifecycle_conn, table, lineage=lineage) | set().union(
            *(_ids(app_conn, table, p, lineage) for p in _purposes(app_conn)))
        if rows:
            assert rows <= side, f"{handle} rows on the wrong side in app.{table}"


@pytest.fixture
def committed_lineage(super_conn, seeded):
    lineage = make_lineage(super_conn, ["LOAN_ASSESSMENT"])
    super_conn.commit()
    yield lineage
    super_conn.rollback()
    drop_principal(super_conn, lineage["principal_id"])
    super_conn.commit()


def _erase_lineage(conn, lineage_id) -> dict[str, int]:
    return {
        table: conn.execute(f"DELETE FROM app.{table} WHERE lineage_id = %s", (lineage_id,)).rowcount
        for table in ERASE_ORDER
    }


@pytest.mark.attack("D9")
def test_d9_lifecycle_cannot_delete_an_active_lineage(lifecycle_conn, super_conn, committed_lineage):
    with lifecycle_conn.transaction():
        deleted = _erase_lineage(lifecycle_conn, committed_lineage["lineage_id"])
    assert deleted == {t: 0 for t in ERASE_ORDER}
    remaining = super_conn.execute(
        "SELECT count(*) FROM app.txn WHERE lineage_id = %s", (committed_lineage["lineage_id"],)
    ).fetchone()[0]
    super_conn.rollback()
    assert remaining == len(committed_lineage["txn_ids"])


@pytest.mark.attack("D9")
def test_d9_lifecycle_erases_every_row_of_a_withdrawn_lineage(lifecycle_conn, super_conn,
                                                               committed_lineage):
    lineage_id = committed_lineage["lineage_id"]
    super_conn.execute(
        "UPDATE consent.consent_artefact SET status = 'WITHDRAWN' WHERE artefact_id = %s",
        (committed_lineage["artefact_id"],),
    )
    super_conn.commit()
    with lifecycle_conn.transaction():
        deleted = _erase_lineage(lifecycle_conn, lineage_id)
    assert deleted == {"txn": len(committed_lineage["txn_ids"]), "loan_application": 0,
                       "account": 1, "customer": 1}
    left = {
        t: super_conn.execute(f"SELECT count(*) FROM app.{t} WHERE lineage_id = %s",
                              (lineage_id,)).fetchone()[0]
        for t in ERASE_ORDER
    }
    super_conn.rollback()
    assert left == {t: 0 for t in ERASE_ORDER}


@pytest.mark.parametrize("table", sorted(KEYS))
def test_lifecycle_cannot_read_personal_data_columns(lifecycle_conn, owner_conn, table):
    # WHERE false reaches no row: a refusal can only be the column privilege.
    columns = [r[0] for r in owner_conn.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass"
        " AND attnum > 0 AND NOT attisdropped", (f"app.{table}",)).fetchall()]
    personal = [c for c in columns if c not in LIFECYCLE_READABLE[table]]
    assert personal
    for statement in [f"SELECT * FROM app.{table} WHERE false"] + [
        f"SELECT {c} FROM app.{table} WHERE false" for c in personal
    ]:
        with pytest.raises(errors.InsufficientPrivilege), lifecycle_conn.transaction():
            lifecycle_conn.execute(statement)


@pytest.mark.parametrize("table", sorted(KEYS))
def test_lifecycle_cannot_insert_or_update(lifecycle_conn, table):
    for statement in [
        # not the key: identity columns reject the UPDATE before privileges are checked
        f"UPDATE app.{table} SET collected_at = collected_at WHERE false",
        f"INSERT INTO app.{table} DEFAULT VALUES",
    ]:
        with pytest.raises(errors.InsufficientPrivilege), lifecycle_conn.transaction():
            lifecycle_conn.execute(statement)
