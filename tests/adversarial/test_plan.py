"""Plan verification (ROADMAP_V2 M3): the policy's artefact lookup uses the lineage index, index-only.

Backs the claim behind the read-overhead figures: each row read pays one
index lookup of its lineage, never a scan of the consent tables. The check is
run on the real plan of a whole-table count as adce_app; the detection test
drops the index inside a rolled-back transaction and shows the same check
then reports the lookup as missing, so it is not vacuous.
"""

import json

import pytest

LINEAGE_INDEX = "consent_artefact_one_active_per_lineage"
COUNT = "SELECT count(*) FROM app.txn"


def _nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from _nodes(child)


def lookups(plan) -> dict:
    """The artefact lookups in a plan: index-only scans on the lineage index, and any scan of
    consent_artefact that is not one."""
    nodes = list(_nodes(plan[0]["Plan"]))
    index_only = [n for n in nodes if n["Node Type"] == "Index Only Scan"
                  and n.get("Index Name") == LINEAGE_INDEX]
    other = [n for n in nodes if n.get("Relation Name") == "consent_artefact"
             and not (n["Node Type"] == "Index Only Scan" and n.get("Index Name") == LINEAGE_INDEX)]
    return {"index_only": index_only, "other": other,
            "heap_fetches": sum(n.get("Heap Fetches", 0) for n in index_only)}


def _explain(conn):
    return json.loads(json.dumps(conn.execute(
        f"EXPLAIN (ANALYZE, FORMAT JSON) {COUNT}").fetchone()[0]))


@pytest.fixture
def vacuumed(super_conn):
    # Index-only scans avoid the heap only for all-visible pages; VACUUM sets the visibility map.
    super_conn.autocommit = True
    super_conn.execute("VACUUM ANALYZE consent.consent_artefact")
    super_conn.autocommit = False


def test_policy_lookup_is_an_index_only_scan_on_the_lineage_index(app_conn, vacuumed):
    with app_conn.transaction():
        app_conn.execute("SET LOCAL app.purpose = 'LOAN_ASSESSMENT'")
        found = lookups(_explain(app_conn))
    assert found["index_only"], "no index-only scan on the lineage index"
    assert found["other"] == [], [n["Node Type"] for n in found["other"]]
    assert found["heap_fetches"] == 0


def test_detects_a_missing_lineage_index(super_conn):
    with super_conn.transaction(force_rollback=True):
        super_conn.execute(f"DROP INDEX consent.{LINEAGE_INDEX}")
        super_conn.execute("SET LOCAL ROLE adce_app")
        super_conn.execute("SET LOCAL app.purpose = 'LOAN_ASSESSMENT'")
        found = lookups(_explain(super_conn))
    assert found["index_only"] == []
    assert found["other"], "without the index the lookup must show up as another scan"
