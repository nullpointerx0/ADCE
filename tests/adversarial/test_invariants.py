"""Schema invariants, docs/evaluation/TESTING.md section 3.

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


UNCOVERED_GRANTS = """
    WITH grants AS (
      SELECT table_name, grantee, privilege_type
      FROM information_schema.role_table_grants WHERE table_schema = 'app'
      UNION
      SELECT table_name, grantee, privilege_type
      FROM information_schema.role_column_grants WHERE table_schema = 'app'
    )
    SELECT g.table_name, g.grantee, g.privilege_type
    FROM grants g
    JOIN pg_class c ON c.relname = g.table_name AND c.relnamespace = 'app'::regnamespace
    WHERE g.grantee <> pg_get_userbyid(c.relowner)
      AND NOT EXISTS (
        SELECT 1 FROM pg_policy p
        WHERE p.polrelid = c.oid
          AND g.privilege_type IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')
          AND p.polcmd::text IN ('*', CASE g.privilege_type
                                        WHEN 'SELECT' THEN 'r' WHEN 'INSERT' THEN 'a'
                                        WHEN 'UPDATE' THEN 'w' WHEN 'DELETE' THEN 'd' END)
          AND (0 = ANY (p.polroles)
               OR (g.grantee <> 'PUBLIC' AND g.grantee::regrole = ANY (p.polroles)))
      )
    ORDER BY 1, 2, 3
"""


def _uncovered_grants(conn):
    """Every (table, grantee, operation) granted on a governed table, at table
    or column level, to a role other than the owner, with no policy for that
    operation and role. TRUNCATE, REFERENCES and TRIGGER can never be covered
    by a policy, so any grant of them is reported."""
    return conn.execute(UNCOVERED_GRANTS).fetchall()


def test_2_every_granted_operation_has_a_policy(owner_conn):
    # TESTING_V2.md section 1, check 2 replaced: reads table-level and
    # column-level grants, since adce_app's UPDATE and adce_lifecycle's SELECT
    # are now granted per column.
    uncovered = _uncovered_grants(owner_conn)
    assert uncovered == [], f"granted operations with no policy (table, role, op): {uncovered}"


@pytest.mark.parametrize(
    "grant",
    [
        "GRANT INSERT (amount) ON app.txn TO adce_lifecycle",
        "GRANT INSERT ON app.txn TO adce_lifecycle",
        "GRANT UPDATE (amount) ON app.txn TO adce_lifecycle",
        "GRANT TRUNCATE ON app.txn TO adce_app",
    ],
)
def test_2_detects_a_grant_with_no_policy(owner_conn, grant):
    # Demonstration that check 2 is not vacuous, column-level grants included.
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute(grant)
        assert _uncovered_grants(owner_conn) != []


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


@pytest.mark.parametrize("role", ["adce_app", "adce_lifecycle", "adce_ingest"])
def test_4_runtime_roles_are_unprivileged_and_own_nothing(owner_conn, role):
    super_, bypass, createrole, createdb = owner_conn.execute(
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb"
        " FROM pg_roles WHERE rolname = %s",
        (role,),
    ).fetchone()
    assert not (super_ or bypass or createrole or createdb)

    owned = owner_conn.execute(
        """
        SELECT classid::regclass, objid FROM pg_shdepend
        WHERE refobjid = %s::regrole AND deptype = 'o'
          AND dbid IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))
        """,
        (role,),
    ).fetchall()
    assert owned == [], f"{role} owns objects: {owned}"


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


def test_8_every_forced_rls_app_table_has_a_category(owner_conn):
    # The installer refuses without one; this catches the table being added
    # in a migration before anyone runs the installer (FIXES.md item 5).
    missing = owner_conn.execute(
        """
        SELECT c.relname FROM pg_class c
        WHERE c.relnamespace = 'app'::regnamespace AND c.relkind IN ('r', 'p')
          AND c.relforcerowsecurity
          AND NOT EXISTS (SELECT 1 FROM consent.table_category tc
                          WHERE tc.schema_name = 'app' AND tc.table_name = c.relname)
        """
    ).fetchall()
    assert missing == [], f"forced-RLS tables in app with no table_category row: {missing}"
    mapped = dict(owner_conn.execute(
        "SELECT table_name, category_code FROM consent.table_category WHERE schema_name = 'app'"
    ).fetchall())
    # DECISIONS.md D2, as confirmed.
    assert mapped == {"customer": "CONTACT_DETAILS", "account": "ACCOUNT_DETAILS",
                      "txn": "BANK_TRANSACTIONS", "loan_application": "LOAN_DETAILS"}


def test_8_detects_a_governed_table_with_no_category(owner_conn):
    # Demonstration that check 8 is not vacuous.
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute(
            "DELETE FROM consent.table_category WHERE schema_name = 'app' AND table_name = 'txn'"
        )
        with pytest.raises(AssertionError):
            test_8_every_forced_rls_app_table_has_a_category(owner_conn)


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


def test_12_adce_app_cannot_update_row_tags_or_write_collected_at(owner_conn):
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
        # Nor may it supply collected_at on INSERT (migration 018): the default
        # always applies. has_column_privilege reports table-level grants too,
        # so a later blanket GRANT INSERT fails this as well.
        assert not owner_conn.execute(
            "SELECT has_column_privilege('adce_app', %s, 'collected_at', 'INSERT')", (table,)
        ).fetchone()[0], f"adce_app can INSERT {table}.collected_at"
        assert owner_conn.execute(
            "SELECT has_any_column_privilege('adce_app', %s, 'INSERT')", (table,)
        ).fetchone()[0], table


# What adce_lifecycle may read of each governed table: enough to target a
# DELETE, nothing of the row's contents (DECISIONS.md D1, amended 2026-11-01).
LIFECYCLE_READABLE = {
    "customer": {"customer_id", "lineage_id", "collected_at"},
    "account": {"account_id", "lineage_id", "collected_at"},
    "txn": {"txn_id", "lineage_id", "collected_at"},
    "loan_application": {"application_id", "lineage_id", "collected_at"},
}


@pytest.mark.parametrize("table", sorted(GOVERNED_TABLES))
def test_lifecycle_reads_only_targeting_columns(owner_conn, table):
    columns = owner_conn.execute(
        "SELECT attname, has_column_privilege('adce_lifecycle', attrelid, attnum, 'SELECT')"
        " FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped",
        (f"app.{table}",),
    ).fetchall()
    readable = {name for name, allowed in columns if allowed}
    assert readable == LIFECYCLE_READABLE[table]


@pytest.mark.parametrize("table", sorted(GOVERNED_TABLES))
def test_lifecycle_cannot_insert_or_update(owner_conn, table):
    for privilege in ("INSERT", "UPDATE"):
        assert not owner_conn.execute(
            "SELECT has_any_column_privilege('adce_lifecycle', %s, %s)",
            (f"app.{table}", privilege),
        ).fetchone()[0], f"adce_lifecycle holds {privilege} on app.{table}"


def test_lifecycle_can_use_pg_cron(owner_conn):
    # Requirement for the M4 lifecycle jobs, which run under pg_cron as adce_lifecycle.
    assert owner_conn.execute(
        "SELECT has_schema_privilege('adce_lifecycle', 'cron', 'USAGE')"
    ).fetchone()[0]


@pytest.mark.parametrize("role", ["adce_app", "adce_lifecycle", "adce_ingest"])
def test_13_runtime_roles_cannot_create_functions(owner_conn, role):
    # A function whose definition SETs app.purpose would change the purpose
    # for the call without set_config, reopening A5b. So no runtime role may
    # create anything: no CREATE on any schema (pg_temp included, via TEMP),
    # and no CREATE on the database, which would let it make a schema.
    schemas = owner_conn.execute(
        "SELECT nspname FROM pg_namespace"
        " WHERE has_schema_privilege(%s, oid, 'CREATE')",
        (role,),
    ).fetchall()
    assert schemas == [], f"{role} can create objects in {schemas}"
    for privilege in ("CREATE", "TEMPORARY"):
        assert not owner_conn.execute(
            "SELECT has_database_privilege(%s, current_database(), %s)", (role, privilege)
        ).fetchone()[0], f"{role} holds {privilege} on the database"


def test_13_no_function_sets_the_purpose(owner_conn):
    # An existing function with SET app.purpose in its definition would be the
    # same toggle, callable without creating anything.
    functions = owner_conn.execute(
        "SELECT oid::regprocedure::text FROM pg_proc"
        " WHERE EXISTS (SELECT 1 FROM unnest(proconfig) c WHERE c LIKE 'app.purpose=%%')"
    ).fetchall()
    assert functions == []


@pytest.mark.parametrize(
    "grant",
    [
        "GRANT CREATE ON SCHEMA app TO adce_app",
        "GRANT TEMPORARY ON DATABASE adce TO adce_app",
        "GRANT CREATE ON SCHEMA public TO adce_lifecycle",
    ],
)
def test_13_detects_a_grant_that_would_allow_creating_a_function(owner_conn, grant):
    # Demonstration that check 13 is not vacuous.
    role = grant.rsplit(" ", 1)[-1]
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute(grant)
        with pytest.raises(AssertionError):
            test_13_runtime_roles_cannot_create_functions(owner_conn, role)


# What adce_lifecycle may read in schema consent: its predicate's inputs and
# its task queue, nothing about principals (DECISIONS.md D1, D5).
LIFECYCLE_CONSENT_READABLE = {
    "consent_artefact": {"artefact_id", "lineage_id", "status", "consent_start",
                         "consent_expiry", "data_life_days"},
    "artefact_purpose": None,  # None: every column
    "artefact_category": None,
    "erasure_task": None,
    # D5, amended 2026-11-21: the erasure worker targets a principal by key and
    # rewrites its handle; it reads no other column of data_principal.
    "data_principal": {"principal_id", "cm_handle"},
}


def test_lifecycle_reads_only_its_predicate_inputs_in_consent(owner_conn):
    tables = owner_conn.execute(
        "SELECT c.relname, a.attname, has_column_privilege('adce_lifecycle', c.oid, a.attnum, 'SELECT')"
        " FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid"
        " WHERE c.relnamespace = 'consent'::regnamespace AND c.relkind = 'r'"
        " AND a.attnum > 0 AND NOT a.attisdropped"
    ).fetchall()
    readable: dict[str, set] = {}
    columns: dict[str, set] = {}
    for table, column, allowed in tables:
        columns.setdefault(table, set()).add(column)
        if allowed:
            readable.setdefault(table, set()).add(column)
    expected = {t: (cols if cols is not None else columns[t])
                for t, cols in LIFECYCLE_CONSENT_READABLE.items()}
    assert readable == expected


def test_lifecycle_access_to_principals_is_exactly_the_d5_columns(owner_conn):
    # DECISIONS.md D5, amended 2026-11-21: SELECT (principal_id, cm_handle) and
    # UPDATE (cm_handle), column-scoped, and no table-level privilege at all.
    for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES"):
        assert not owner_conn.execute(
            "SELECT has_table_privilege('adce_lifecycle', 'consent.data_principal', %s)",
            (privilege,),
        ).fetchone()[0], privilege
    columns = owner_conn.execute(
        """
        SELECT a.attname, p.privilege FROM pg_attribute a
        CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS p(privilege)
        WHERE a.attrelid = 'consent.data_principal'::regclass AND a.attnum > 0 AND NOT a.attisdropped
          AND has_column_privilege('adce_lifecycle', a.attrelid, a.attnum, p.privilege)
        ORDER BY 1, 2
        """
    ).fetchall()
    assert columns == [("cm_handle", "SELECT"), ("cm_handle", "UPDATE"), ("principal_id", "SELECT")]


def test_lifecycle_can_rewrite_a_handle_with_only_those_columns(lifecycle_conn):
    # PostgreSQL needs SELECT on every column the statement reads: here cm_handle
    # in the SET expression and principal_id in the WHERE clause. Rolled back.
    import psycopg

    with lifecycle_conn.transaction(force_rollback=True):
        principal = lifecycle_conn.execute(
            "SELECT principal_id FROM consent.data_principal LIMIT 1").fetchone()[0]
        changed = lifecycle_conn.execute(
            "UPDATE consent.data_principal SET cm_handle = 'erased:' || md5(cm_handle)"
            " WHERE principal_id = %s", (principal,)).rowcount
        assert changed == 1
    for statement in ("SELECT created_at FROM consent.data_principal LIMIT 1",
                      "UPDATE consent.data_principal SET principal_id = principal_id",
                      "DELETE FROM consent.data_principal"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), lifecycle_conn.transaction():
            lifecycle_conn.execute(statement)


def test_7c_adce_app_cannot_write_the_audit_log(owner_conn):
    # Audit events are written by projection and withdrawal (as the owner) and
    # by the lifecycle worker; an application has no reason to add one, and
    # with no hash trigger yet it could add rows with any hash it likes.
    assert not owner_conn.execute(
        "SELECT has_table_privilege('adce_app', 'consent.consent_event', 'INSERT')"
    ).fetchone()[0]
    assert owner_conn.execute(
        """
        SELECT a.attname FROM pg_attribute a
        WHERE a.attrelid = 'consent.consent_event'::regclass AND a.attnum > 0
          AND has_column_privilege('adce_app', a.attrelid, a.attnum, 'INSERT')
        """
    ).fetchall() == []


def test_7c_adce_app_insert_into_the_audit_log_is_refused(app_conn):
    import psycopg

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute(
            "INSERT INTO consent.consent_event (artefact_id, event_type, actor, prev_hash, hash)"
            " SELECT artefact_id, 'GRANTED', 'attacker', repeat('0', 64), repeat('f', 64)"
            " FROM consent.consent_artefact LIMIT 1"
        )


INGEST_TABLE_GRANTS = {
    # (table, privilege) pairs adce_ingest holds in schema consent (migration 022).
    ("consent_manager", "SELECT"), ("data_fiduciary", "SELECT"), ("purpose", "SELECT"),
    ("data_category", "SELECT"),
    ("data_principal", "SELECT"), ("data_principal", "INSERT"),
    ("consent_artefact", "SELECT"), ("consent_artefact", "INSERT"),
    ("artefact_purpose", "SELECT"), ("artefact_purpose", "INSERT"),
    ("artefact_category", "SELECT"), ("artefact_category", "INSERT"),
    ("consent_event", "INSERT"),
    ("erasure_task", "SELECT"), ("erasure_task", "INSERT"),
}


def test_ingest_role_holds_exactly_its_consent_grants(owner_conn):
    rows = owner_conn.execute(
        """
        SELECT table_name, privilege_type FROM information_schema.role_table_grants
        WHERE grantee = 'adce_ingest' AND table_schema = 'consent'
        """
    ).fetchall()
    assert set(rows) == INGEST_TABLE_GRANTS
    columns = owner_conn.execute(
        """
        SELECT table_name, column_name, privilege_type FROM information_schema.column_privileges
        WHERE grantee = 'adce_ingest' AND table_schema = 'consent' AND privilege_type = 'UPDATE'
        """
    ).fetchall()
    assert columns == [("consent_artefact", "status", "UPDATE")]


def test_ingest_role_has_no_access_to_governed_tables(owner_conn):
    rows = owner_conn.execute(
        """
        SELECT c.relname, p.privilege FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE')) AS p(privilege)
        WHERE n.nspname = 'app' AND c.relkind = 'r'
          AND has_table_privilege('adce_ingest', c.oid, p.privilege)
        """
    ).fetchall()
    assert rows == []
    assert not owner_conn.execute(
        "SELECT has_schema_privilege('adce_ingest', 'app', 'USAGE')").fetchone()[0]


# Invariant check 11 (TESTING_V2.md section 1, D6): no module under src/adce
# imports anything under bench/, so the simulated cache can never reach the
# enforcement path.
def _bench_imports(source: str) -> list[str]:
    import ast

    found = []
    for node in ast.walk(ast.parse(source)):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
        found += [n for n in names if n == "bench" or n.startswith("bench.")]
    return found


def test_no_module_under_src_imports_bench():
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "src" / "adce"
    files = list(src.rglob("*.py"))
    assert files
    offenders = {str(p.relative_to(src)): hits for p in files
                 if (hits := _bench_imports(p.read_text(encoding="utf-8")))}
    assert offenders == {}


def test_check_11_is_not_vacuous():
    assert _bench_imports("from bench.sim import cache_sim\nimport bench\nimport benchmark") == \
        ["bench.sim", "bench"]
