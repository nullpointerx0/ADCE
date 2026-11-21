"""The verifier against the live database (POLICY_COMPILER.md, M6).

Every proof here reads the policies back from pg_policy as PostgreSQL stores
them. Tests that change policies do it inside a transaction that rolls back;
tests that make the installer record a refused attempt delete the rows they
added, so the shared database ends as it began.
"""

import pytest

from adce.api.main import POLICY_COUNTS
from adce.compiler import install
from adce.verifier import assumptions, mutate
from adce.verifier import verify as verifier

POLICIES = "SELECT polrelid::regclass::text, polname, pg_get_expr(polqual, polrelid) FROM pg_policy ORDER BY 1, 2"


@pytest.fixture
def records(owner_conn):
    """Remove the policy_version rows a test makes the installer write."""
    owner_conn.rollback()
    first = owner_conn.execute("SELECT coalesce(max(policy_id), 0) FROM consent.policy_version").fetchone()[0]
    owner_conn.commit()
    yield
    owner_conn.rollback()
    owner_conn.execute("DELETE FROM consent.verification_result WHERE policy_id > %s", (first,))
    owner_conn.execute("DELETE FROM consent.policy_version WHERE policy_id > %s", (first,))
    owner_conn.commit()


def test_every_installed_clause_is_faithful(owner_conn):
    reports = verifier.verify_all(owner_conn)
    clauses = [c for r in reports for c in r.clauses]
    assert len(clauses) == 8 * len(reports) == 32
    assert all(c.outcome == verifier.FAITHFUL for c in clauses), [
        (c.table, c.command, c.clause, c.outcome, c.reason) for c in clauses if c.outcome != "FAITHFUL"]


def test_every_installed_policy_has_a_faithful_record_of_its_stored_text(owner_conn):
    live = owner_conn.execute(POLICIES).fetchall()
    governed = [p for p in live if p[0].startswith("app.")]
    recorded = owner_conn.execute(
        "SELECT p.table_name, p.policy_name, p.policy_ir ->> 'using', v.outcome"
        " FROM consent.policy_version p JOIN consent.verification_result v USING (policy_id)"
        " WHERE p.installed ORDER BY 1, 2").fetchall()
    assert [(t, n, u) for t, n, u, _ in recorded] == governed
    assert {outcome for *_, outcome in recorded} == {"FAITHFUL"}


def test_health_counts_come_from_the_records(app_conn):
    verified, unverified, failed = app_conn.execute(POLICY_COUNTS).fetchone()
    assert (verified, unverified, failed) == (28, 0, 0)


def test_a_policy_changed_after_installation_is_no_longer_verified(owner_conn, app_conn):
    # The round trip: health compares the text PostgreSQL enforces with the text
    # that was proven, so an edit made after installation is visible.
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute("ALTER POLICY txn_consent ON app.txn USING (true)")
        verified, unverified, _ = owner_conn.execute(POLICY_COUNTS).fetchone()
        assert (verified, unverified) == (27, 1)
        report = verifier.verify_table(owner_conn, "txn")
        select = next(c for c in report.clauses if (c.role, c.command) == ("adce_app", "SELECT"))
        assert select.outcome == verifier.OVER


@pytest.mark.parametrize("mutation", mutate.COMPILER, ids=lambda m: m.id)
def test_compiler_mutation_is_detected(owner_conn, mutation):
    result = mutate.run_compiler_mutation(owner_conn, mutation)
    assert result.observed == mutation.expected, result.detail


def test_m16_leaves_the_read_property_faithful(owner_conn):
    # Read and create are separate properties: dropping condition 7 from the
    # INSERT check admits no extra reads.
    m16 = next(m for m in mutate.COMPILER if m.id == "M16")
    result = mutate.run_compiler_mutation(owner_conn, m16)
    assert "other clauses not FAITHFUL" not in result.detail


@pytest.mark.parametrize("artefact_result", ["A1", "A2", "A3", "A4", "A5", "A6"])
def test_artefact_mutation_is_caught(owner_conn, artefact_result):
    results = {r.id: r for r in mutate.artefact_results(owner_conn)}
    assert results[artefact_result].detected, results[artefact_result]


def test_install_refuses_an_over_permissive_rendering_and_records_it(owner_conn, app_conn, records):
    before = owner_conn.execute(POLICIES).fetchall()
    owner_conn.commit()
    m1 = next(m for m in mutate.COMPILER if m.id == "M1")

    def render(table, category):
        specs = install.policy_specs(table, category)
        return [m1.mutate(s) if s.name == m1.policy else s for s in specs] if table == "txn" else specs

    with pytest.raises(install.Refused, match="app.txn adce_app SELECT USING: OVER_PERMISSIVE"):
        install.install(owner_conn, render=render)
    assert owner_conn.execute(POLICIES).fetchall() == before
    failed = owner_conn.execute(
        "SELECT p.policy_name, v.outcome, v.counterexample IS NOT NULL"
        " FROM consent.policy_version p JOIN consent.verification_result v USING (policy_id)"
        " WHERE NOT p.installed AND v.outcome <> 'FAITHFUL'").fetchall()
    assert ("txn_consent", "OVER_PERMISSIVE", True) in failed
    owner_conn.commit()
    _, _, failed_count = app_conn.execute(POLICY_COUNTS).fetchone()
    assert failed_count >= 1


def test_unknown_blocks_installation(owner_conn, records):
    before = owner_conn.execute(POLICIES).fetchall()
    owner_conn.commit()
    with pytest.raises(install.Refused, match="UNKNOWN"):
        install.install(owner_conn, rlimit=1)
    assert owner_conn.execute(POLICIES).fetchall() == before


def test_a_missing_schema_constraint_refuses_the_proof(owner_conn):
    # The proof assumes data_life_days <= 36500 because a CHECK enforces it.
    # Without the CHECK the assumption is unfounded, so the proof is refused.
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute(
            "ALTER TABLE consent.consent_artefact DROP CONSTRAINT consent_artefact_data_life_days_max")
        with pytest.raises(assumptions.AssumptionNotEnforced, match="data_life_days_max"):
            verifier.verify_table(owner_conn, "txn")


def test_counterexample_reproduces_against_the_seed(owner_conn, super_conn):
    m1 = next(m for m in mutate.COMPILER if m.id == "M1")
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute("DROP POLICY txn_consent ON app.txn")
        spec = next(s for s in install.policy_specs("txn", "BANK_TRANSACTIONS") if s.name == "txn_consent")
        owner_conn.execute(m1.mutate(spec).ddl())
        report = verifier.verify_table(owner_conn, "txn")
    select = next(c for c in report.clauses if (c.role, c.command) == ("adce_app", "SELECT"))
    state = select.counterexample["over"]
    admitted = None
    for statement in state["repro_sql"].split(";\n"):
        statement = statement.strip().rstrip(";")
        body = "\n".join(line for line in statement.splitlines() if not line.startswith("--")).strip()
        if body in ("", "BEGIN", "ROLLBACK"):
            continue
        cursor = super_conn.execute(body)
        if body.startswith("SELECT ("):
            admitted = cursor.fetchone()[0]
    super_conn.rollback()
    # The mutated policy admits the row although the specification does not.
    assert state["specification_admits_row"] is False
    assert admitted is True
