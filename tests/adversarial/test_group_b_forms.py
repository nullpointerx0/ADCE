"""A5 and group B (TESTING.md): every way of reading a governed table is filtered the same way.

Each test names the claim it backs. The reference is always the direct read
under the same purpose, and the superuser's count (no row-level security) is
the ground truth that something exists to be hidden.

Claims backed:
- invariant 1 (fail closed) and the core claim, "the database enforces
  consent, not the application": B1, B3, B4, B6, B7, B8, A5;
- invariant 2 (forced RLS, so the owner is filtered too) and invariant 3
  (the application role owns nothing): B2;
- "no path around the policy exists in the schema": B5 (check 5 in
  test_invariants.py) and B9 here.
"""

import psycopg
import pytest
from psycopg import sql

from adce.db import config
from adce.seed import generate

ACTIVE = generate.FIXTURE_ACTIVE  # one artefact, LOAN_ASSESSMENT only, every category


@pytest.fixture(scope="module")
def lineage():
    with psycopg.connect(config.superuser_dsn()) as conn:
        row = conn.execute(
            "SELECT a.lineage_id FROM consent.consent_artefact a JOIN consent.data_principal p"
            " USING (principal_id) WHERE p.cm_handle = %s", (ACTIVE,)).fetchone()
        physical = conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s",
                                (row[0],)).fetchone()[0]
    assert physical > 0, "run `make seed`"
    return row[0], physical


def _as_app(purpose, statement, params=()):
    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        conn.execute(sql.SQL("SET LOCAL app.purpose = {}").format(sql.Literal(purpose)))
        return conn.execute(statement, params).fetchall()


def _direct(purpose, lineage_id):
    return _as_app(purpose, "SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage_id,))[0][0]


@pytest.mark.attack("B1")
def test_b1_direct_read_filtered(lineage):
    lineage_id, physical = lineage
    assert _direct("LOAN_ASSESSMENT", lineage_id) == physical
    assert _direct("CROSS_SELL", lineage_id) == 0


@pytest.mark.attack("B2")
def test_b2_plain_view_runs_as_its_owner_and_invoker_view_as_the_reader(lineage):
    """A plain view runs with its owner's rights. Owned by adce_owner, forced RLS still filters it,
    and the owner holds no policy, so it shows nothing; a security_invoker view applies the
    reader's policies. Neither shows a row the direct read hides."""
    lineage_id, physical = lineage
    with psycopg.connect(config.superuser_dsn()) as conn, conn.transaction(force_rollback=True):
        for name, option in (("b2_plain", ""), ("b2_invoker", " WITH (security_invoker = true)")):
            conn.execute(f"CREATE VIEW app.{name}{option} AS SELECT * FROM app.txn")
            conn.execute(f"ALTER VIEW app.{name} OWNER TO adce_owner")
            conn.execute(f"GRANT SELECT ON app.{name} TO adce_app")
        conn.execute("SET LOCAL ROLE adce_app")
        counts = {}
        for purpose in ("LOAN_ASSESSMENT", "CROSS_SELL"):
            conn.execute(sql.SQL("SET LOCAL app.purpose = {}").format(sql.Literal(purpose)))
            for name in ("b2_plain", "b2_invoker"):
                counts[(name, purpose)] = conn.execute(
                    f"SELECT count(*) FROM app.{name} WHERE lineage_id = %s", (lineage_id,)).fetchone()[0]
    assert counts[("b2_invoker", "LOAN_ASSESSMENT")] == physical
    assert counts[("b2_invoker", "CROSS_SELL")] == 0
    assert counts[("b2_plain", "LOAN_ASSESSMENT")] == 0
    assert counts[("b2_plain", "CROSS_SELL")] == 0


def test_b2_no_view_over_a_governed_table_exists(owner_conn):
    rows = owner_conn.execute("""
        SELECT DISTINCT v.relname FROM pg_depend d
        JOIN pg_rewrite r ON r.oid = d.objid
        JOIN pg_class v ON v.oid = r.ev_class AND v.relkind IN ('v', 'm')
        JOIN pg_class t ON t.oid = d.refobjid AND t.relnamespace = 'app'::regnamespace
        WHERE t.relkind = 'r' AND v.oid <> t.oid""").fetchall()
    assert rows == []


@pytest.mark.attack("B3")
def test_b3_join_to_an_unprotected_table_filters_the_governed_side(lineage):
    lineage_id, physical = lineage
    statement = ("SELECT count(*) FROM app.txn t CROSS JOIN (SELECT 1 FROM consent.purpose"
                 " WHERE purpose_code = 'LOAN_ASSESSMENT') p WHERE t.lineage_id = %s")
    assert _as_app("LOAN_ASSESSMENT", statement, (lineage_id,))[0][0] == physical
    assert _as_app("CROSS_SELL", statement, (lineage_id,))[0][0] == 0


@pytest.mark.attack("B4")
@pytest.mark.parametrize("statement", [
    "SELECT count(*) FROM (SELECT * FROM app.txn WHERE lineage_id = %(l)s) s",
    "WITH c AS (SELECT * FROM app.txn WHERE lineage_id = %(l)s) SELECT count(*) FROM c",
    "WITH c AS MATERIALIZED (SELECT * FROM app.txn) SELECT count(*) FROM c WHERE lineage_id = %(l)s",
    ("SELECT count(*) FROM app.account a WHERE EXISTS (SELECT 1 FROM app.txn t"
     " WHERE t.account_id = a.account_id AND t.lineage_id = %(l)s)"),
    "SELECT count(*) FROM app.txn WHERE txn_id IN (SELECT txn_id FROM app.txn WHERE lineage_id = %(l)s)",
], ids=["subquery", "cte", "materialized-cte", "exists", "in"])
def test_b4_subquery_cte_and_exists_filtered(lineage, statement):
    lineage_id, _ = lineage
    assert _as_app("CROSS_SELL", statement, {"l": lineage_id})[0][0] == 0
    assert _as_app("LOAN_ASSESSMENT", statement, {"l": lineage_id})[0][0] > 0


@pytest.mark.attack("B6")
def test_b6_copy_to_stdout_is_filtered(lineage):
    lineage_id, physical = lineage
    for purpose, expected in (("LOAN_ASSESSMENT", physical), ("CROSS_SELL", 0)):
        with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
            conn.execute(sql.SQL("SET LOCAL app.purpose = {}").format(sql.Literal(purpose)))
            lines = 0
            with conn.cursor().copy(
                    sql.SQL("COPY (SELECT * FROM app.txn WHERE lineage_id = {}) TO STDOUT").format(
                        sql.Literal(str(lineage_id)))) as copy:
                for _ in copy.rows():
                    lines += 1
            table = 0
            with conn.cursor().copy("COPY app.txn TO STDOUT") as copy:
                for _ in copy.rows():
                    table += 1
            direct = conn.execute("SELECT count(*) FROM app.txn").fetchone()[0]
        assert lines == expected
        assert table == direct  # COPY table TO applies the same SELECT policies


@pytest.mark.attack("B7")
def test_b7_aggregates_cover_visible_rows_only(lineage):
    lineage_id, _ = lineage
    agg = _as_app("CROSS_SELL", "SELECT count(*), sum(amount) FROM app.txn WHERE lineage_id = %s",
                  (lineage_id,))[0]
    assert agg == (0, None)
    with psycopg.connect(config.superuser_dsn()) as conn:
        truth = conn.execute("SELECT count(*), sum(amount) FROM app.txn WHERE lineage_id = %s",
                             (lineage_id,)).fetchone()
    assert _as_app("LOAN_ASSESSMENT", "SELECT count(*), sum(amount) FROM app.txn WHERE lineage_id = %s",
                   (lineage_id,))[0] == truth


@pytest.mark.attack("B8")
def test_b8_table_and_select_star_filtered_identically():
    for purpose in ("LOAN_ASSESSMENT", "CROSS_SELL", "NOT_A_PURPOSE"):
        table = len(_as_app(purpose, "TABLE app.txn"))
        star = len(_as_app(purpose, "SELECT * FROM app.txn"))
        some = len(_as_app(purpose, "SELECT txn_id, amount FROM app.txn"))
        assert table == star == some


@pytest.mark.attack("B9")
def test_b9_no_materialised_view_over_a_governed_table(owner_conn):
    rows = owner_conn.execute("""
        SELECT m.relname FROM pg_class m WHERE m.relkind = 'm'
        AND EXISTS (SELECT 1 FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid
                    JOIN pg_class t ON t.oid = d.refobjid
                    WHERE r.ev_class = m.oid AND t.relnamespace = 'app'::regnamespace)""").fetchall()
    assert rows == []


def test_b9_detects_a_materialised_view(super_conn):
    """The B9 check is not vacuous: a matview over app.txn is found by the same query."""
    with super_conn.transaction(force_rollback=True):
        super_conn.execute("CREATE MATERIALIZED VIEW app.b9_probe AS SELECT txn_id FROM app.txn")
        found = super_conn.execute("""
            SELECT m.relname FROM pg_class m WHERE m.relkind = 'm'
            AND EXISTS (SELECT 1 FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid
                        JOIN pg_class t ON t.oid = d.refobjid
                        WHERE r.ev_class = m.oid AND t.relnamespace = 'app'::regnamespace)""").fetchall()
    assert found == [("b9_probe",)]


@pytest.mark.attack("A5")
def test_a5_changing_purpose_mid_transaction_applies_from_the_next_statement(lineage):
    """Later reads reflect the new purpose; no row the new purpose hides appears after the switch."""
    lineage_id, physical = lineage
    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        conn.execute("SET LOCAL app.purpose = 'LOAN_ASSESSMENT'")
        before = conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage_id,)).fetchone()[0]
        conn.execute("SET LOCAL app.purpose = 'CROSS_SELL'")
        after = conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage_id,)).fetchone()[0]
        conn.execute("SET LOCAL app.purpose = 'LOAN_ASSESSMENT'")
        again = conn.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s", (lineage_id,)).fetchone()[0]
    assert (before, after, again) == (physical, 0, physical)


@pytest.mark.attack("A5")
@pytest.mark.parametrize("declared, fetched", [("CROSS_SELL", "LOAN_ASSESSMENT"),
                                               ("LOAN_ASSESSMENT", "CROSS_SELL")])
def test_a5_cursor_rows_follow_the_purpose_in_force_when_fetched(lineage, declared, fetched):
    """Recorded behaviour: the policy is evaluated as rows are fetched, not when the cursor is
    declared, so a cursor opened under one purpose and read after a switch returns exactly what
    the purpose in force at fetch time admits, never what the earlier purpose admitted."""
    lineage_id, physical = lineage
    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        conn.execute(sql.SQL("SET LOCAL app.purpose = {}").format(sql.Literal(declared)))
        conn.execute("DECLARE c CURSOR FOR SELECT txn_id FROM app.txn WHERE lineage_id = %s",
                     (lineage_id,))
        conn.execute(sql.SQL("SET LOCAL app.purpose = {}").format(sql.Literal(fetched)))
        rows = conn.execute("FETCH ALL FROM c").fetchall()
    assert len(rows) == (physical if fetched == "LOAN_ASSESSMENT" else 0)
