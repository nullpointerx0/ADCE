"""Every enforcement predicate comes from src/adce/compiler/semantics.py.

Two ways it could stop being true, one test each: predicate text written
somewhere else in the repository, and an installed policy that no longer
matches what semantics.py renders.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from adce.compiler import install, semantics

ROOT = Path(__file__).resolve().parents[2]
SEMANTICS = ROOT / "src" / "adce" / "compiler" / "semantics.py"
# Exactly one entry, and no second entry is ever added (DECISIONS.md D8).
# Migration 005 holds the hand-written predicates from before semantics.py
# existed. It is applied, so it cannot be edited (the migration runner's
# checksum refuses that), and its policies are dropped and replaced at install
# time. Any new predicate text belongs in semantics.py, never on this list.
HISTORICAL = {ROOT / "migrations" / "005_row_level_security.sql"}
PREDICATE_FRAGMENTS = [
    "current_setting('app.purpose'",
    "make_interval(days",
    "a.consent_expiry",
    "a.lineage_id =",
]


def test_allowlist_holds_only_migration_005():
    assert HISTORICAL == {ROOT / "migrations" / "005_row_level_security.sql"}


def test_predicate_text_exists_only_in_semantics():
    sources = list((ROOT / "src" / "adce").rglob("*.py")) + list((ROOT / "migrations").glob("*.sql"))
    offenders = []
    for path in sources:
        if path == SEMANTICS or path in HISTORICAL:
            continue
        text = path.read_text(encoding="utf-8")
        offenders += [(path.relative_to(ROOT).as_posix(), f) for f in PREDICATE_FRAGMENTS if f in text]
    assert offenders == [], f"predicate text outside semantics.py: {offenders}"


def test_each_governed_table_has_exactly_the_installed_policies(owner_conn):
    tables = install.governed_tables(owner_conn)
    categories = install.table_categories(owner_conn, tables)
    for table in tables:
        names = owner_conn.execute(
            "SELECT polname FROM pg_policy WHERE polrelid = %s::regclass ORDER BY polname",
            (f"app.{table}",),
        ).fetchall()
        expected = sorted(s.name for s in install.policy_specs(table, categories[table]))
        assert [n for (n,) in names] == expected, table


POLICY_SHAPE = """
    SELECT polcmd, polpermissive, polroles::regrole[]::text,
           pg_get_expr(polqual, polrelid), pg_get_expr(polwithcheck, polrelid)
    FROM pg_policy WHERE polrelid = %s::regclass AND polname = %s
"""


def test_installed_policies_match_semantics(owner_conn):
    # PostgreSQL normalises an expression when it stores it, so a probe policy
    # created from the same spec and the installed policy compare equal exactly
    # when command, role, USING and WITH CHECK are all the same.
    tables = install.governed_tables(owner_conn)
    assert tables
    categories = install.table_categories(owner_conn, tables)
    compared = 0
    with owner_conn.transaction(force_rollback=True):
        for table in tables:
            for spec in install.policy_specs(table, categories[table]):
                probe = replace(spec, name=f"probe_{spec.name}")
                owner_conn.execute(probe.ddl())
                installed, rendered = (
                    owner_conn.execute(POLICY_SHAPE, (f"app.{table}", name)).fetchone()
                    for name in (spec.name, probe.name)
                )
                assert installed == rendered, spec.name
                compared += 1
    assert compared == 6 * len(tables)


@pytest.mark.parametrize("assumption", semantics.ASSUMPTIONS, ids=lambda a: a.enforced_by)
def test_every_proof_assumption_is_enforced_by_the_schema(owner_conn, assumption):
    if assumption.per_governed_table:
        tables = install.governed_tables(owner_conn)
        assert tables
        for table in tables:
            found = owner_conn.execute(
                "SELECT 1 FROM pg_constraint WHERE conrelid = %s::regclass AND conname = %s",
                (f"app.{table}", f"{table}_{assumption.enforced_by}"),
            ).fetchone()
            assert found, f"{assumption.statement!r} has no backing on app.{table}"
        return
    found = owner_conn.execute(
        """
        SELECT EXISTS (SELECT 1 FROM pg_constraint
                       WHERE conname = %(n)s AND connamespace = 'consent'::regnamespace)
            OR EXISTS (SELECT 1 FROM pg_class
                       WHERE relname = %(n)s AND relnamespace = 'consent'::regnamespace)
        """,
        {"n": assumption.enforced_by},
    ).fetchone()[0]
    assert found, f"{assumption.statement!r} has no backing {assumption.enforced_by!r}"
