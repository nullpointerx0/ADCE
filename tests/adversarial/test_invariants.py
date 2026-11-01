"""Schema invariants, docs/TESTING.md section 3.

These read the live catalog, not the code, so they catch a governed table
added without its policy, a role granted too much, or a policy predicate
added without its index.
"""

import pytest

GOVERNED_TABLES = {"customer", "account", "txn", "loan_application"}


def _app_tables(conn) -> set[str]:
    rows = conn.execute(
        """
        SELECT c.relname FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p')
        """
    ).fetchall()
    return {r[0] for r in rows}


def test_governed_tables_exist(owner_conn):
    # Guards the checks below against passing vacuously on an empty schema.
    assert GOVERNED_TABLES <= _app_tables(owner_conn)


def test_1_every_app_table_has_rls_enabled_and_forced(owner_conn):
    unforced = owner_conn.execute(
        """
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p')
          AND NOT (c.relrowsecurity AND c.relforcerowsecurity)
        """
    ).fetchall()
    assert unforced == [], f"tables without enabled and forced RLS: {unforced}"


def test_2_every_app_table_has_a_select_policy_for_adce_app(owner_conn):
    missing = owner_conn.execute(
        """
        SELECT c.relname FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p')
          AND NOT EXISTS (
            SELECT 1 FROM pg_policy p
            WHERE p.polrelid = c.oid
              AND p.polcmd IN ('r', '*')
              AND 'adce_app'::regrole = ANY (p.polroles)
          )
        """
    ).fetchall()
    assert missing == [], f"tables with no SELECT policy for adce_app: {missing}"


def test_3_every_app_table_has_indexed_artefact_fk(owner_conn):
    rows = owner_conn.execute(
        """
        SELECT c.relname,
               a.attnum IS NOT NULL AS has_column,
               EXISTS (
                 SELECT 1 FROM pg_constraint k
                 WHERE k.conrelid = c.oid AND k.contype = 'f'
                   AND k.conkey = ARRAY[a.attnum]
                   AND k.confrelid = 'consent.consent_artefact'::regclass
               ) AS has_fk,
               EXISTS (
                 SELECT 1 FROM pg_index i
                 WHERE i.indrelid = c.oid AND i.indkey[0] = a.attnum
               ) AS has_leading_index
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attribute a
          ON a.attrelid = c.oid AND a.attname = 'artefact_id' AND NOT a.attisdropped
        WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p')
        """
    ).fetchall()
    bad = [r for r in rows if not all(r[1:])]
    assert bad == [], f"(table, has_column, has_fk, has_leading_index): {bad}"


def test_4_adce_app_is_unprivileged_and_owns_nothing(owner_conn):
    super_, bypass, createrole, createdb = owner_conn.execute(
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb"
        " FROM pg_roles WHERE rolname = 'adce_app'"
    ).fetchone()
    assert not (super_ or bypass or createrole or createdb)

    owned = owner_conn.execute(
        """
        SELECT classid::regclass, objid FROM pg_shdepend
        WHERE refobjid = 'adce_app'::regrole AND deptype = 'o'
          AND dbid IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))
        """
    ).fetchall()
    assert owned == [], f"adce_app owns objects: {owned}"


def test_4b_owner_is_not_superuser(owner_conn):
    # If adce_owner were a superuser, FORCE ROW LEVEL SECURITY would not bind it
    # and attack C1 would silently become C2.
    super_, bypass = owner_conn.execute(
        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'adce_owner'"
    ).fetchone()
    assert not super_ and not bypass


def test_5_no_security_definer_function_reads_a_governed_table(owner_conn):
    # plpgsql bodies record no dependencies, so the body text is searched.
    # This over-reports rather than under-reports: a match on any governed
    # table name fails the test and must be inspected.
    rows = owner_conn.execute(
        """
        SELECT p.oid::regprocedure::text FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.prosecdef
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND NOT EXISTS (
            SELECT 1 FROM pg_depend d
            WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
          )
          AND p.prosrc ~* ('\\m(' || %s || ')\\M')
        """,
        ("|".join(sorted(GOVERNED_TABLES)),),
    ).fetchall()
    assert rows == [], f"SECURITY DEFINER functions over governed tables: {rows}"


def test_6_every_policy_referenced_column_is_indexed(owner_conn):
    # CREATE POLICY records a dependency on every column its expressions
    # reference, including columns of tables read inside subqueries. Only
    # policies on governed tables count; extensions such as pg_cron carry
    # policies of their own.
    referenced = owner_conn.execute(
        """
        SELECT DISTINCT d.refobjid::regclass::text, a.attname,
               EXISTS (
                 SELECT 1 FROM pg_index i
                 WHERE i.indrelid = d.refobjid
                   AND d.refobjsubid = ANY (i.indkey::int2[])
               ) AS indexed
        FROM pg_depend d
        JOIN pg_policy pol ON pol.oid = d.objid
        JOIN pg_class governed ON governed.oid = pol.polrelid
        JOIN pg_namespace n ON n.oid = governed.relnamespace AND n.nspname = 'app'
        JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
        WHERE d.classid = 'pg_policy'::regclass
          AND d.refclassid = 'pg_class'::regclass
          AND d.refobjsubid > 0
        """
    ).fetchall()
    columns = {(table, column) for table, column, _ in referenced}
    # Non-vacuity: the reference policy shape must have been found.
    assert {("app.txn", "lineage_id"), ("consent.consent_artefact", "status"),
            ("consent.artefact_purpose", "purpose_code")} <= columns
    unindexed = sorted((t, c) for t, c, indexed in referenced if not indexed)
    assert unindexed == [], f"policy-referenced columns without an index: {unindexed}"


@pytest.mark.parametrize("privilege", ["UPDATE", "DELETE", "TRUNCATE"])
def test_7_consent_event_is_append_only_for_every_role_but_owner(owner_conn, privilege):
    table_grants = owner_conn.execute(
        """
        SELECT acl.grantee::regrole::text FROM pg_class c,
               aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) acl
        WHERE c.oid = 'consent.consent_event'::regclass
          AND acl.privilege_type = %s AND acl.grantee <> c.relowner
        """,
        (privilege,),
    ).fetchall()
    assert table_grants == [], f"{privilege} on consent_event granted to {table_grants}"

    if privilege == "UPDATE":
        column_grants = owner_conn.execute(
            """
            SELECT a.attname, acl.grantee::regrole::text FROM pg_attribute a,
                   aclexplode(a.attacl) acl
            WHERE a.attrelid = 'consent.consent_event'::regclass
              AND acl.privilege_type = 'UPDATE'
            """
        ).fetchall()
        assert column_grants == [], f"column UPDATE grants on consent_event: {column_grants}"


def test_7b_consent_event_owner_is_adce_owner(owner_conn):
    owner = owner_conn.execute(
        "SELECT relowner::regrole::text FROM pg_class"
        " WHERE oid = 'consent.consent_event'::regclass"
    ).fetchone()[0]
    assert owner == "adce_owner"


def test_no_governed_foreign_key_into_consent_cascades(owner_conn):
    # DECISIONS.md D8: a cascading delete from consent into app would be an
    # erasure path outside adce_lifecycle and outside every policy.
    keys = owner_conn.execute(
        """
        SELECT k.conrelid::regclass::text, k.conname, k.confdeltype, k.confupdtype
        FROM pg_constraint k
        JOIN pg_class src ON src.oid = k.conrelid
        JOIN pg_class dst ON dst.oid = k.confrelid
        WHERE k.contype = 'f'
          AND src.relnamespace = 'app'::regnamespace
          AND dst.relnamespace = 'consent'::regnamespace
        """
    ).fetchall()
    # non-vacuity: the four composite lineage keys are among them
    assert sum(name.endswith("_lineage_evidence_fkey") for _, name, _, _ in keys) == 4
    not_no_action = [(t, n, d, u) for t, n, d, u in keys if (d, u) != ("a", "a")]
    assert not_no_action == [], f"keys that cascade, set null or set default: {not_no_action}"


FROZEN_COLUMNS = ("artefact_id", "lineage_id", "collected_at")


def test_12_adce_app_cannot_update_row_tags_or_collected_at(owner_conn):
    # DECISIONS.md D1, amended 2026-11-01. Moving the tags rewrites evidence;
    # moving collected_at forward revives rows past their data life.
    tables = [f"app.{t}" for t in GOVERNED_TABLES]
    for table in tables:
        table_level = owner_conn.execute(
            "SELECT has_table_privilege('adce_app', %s, 'UPDATE')", (table,)
        ).fetchone()[0]
        assert not table_level, f"table-level UPDATE on {table} covers every column"
        for column in FROZEN_COLUMNS:
            assert not owner_conn.execute(
                "SELECT has_column_privilege('adce_app', %s, %s, 'UPDATE')", (table, column)
            ).fetchone()[0], f"adce_app can UPDATE {table}.{column}"
        # non-vacuity: the rest of the row is still maintainable
        assert owner_conn.execute(
            "SELECT has_any_column_privilege('adce_app', %s, 'UPDATE')", (table,)
        ).fetchone()[0], table
