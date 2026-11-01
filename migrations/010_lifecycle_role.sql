-- The lifecycle role, DECISIONS.md D1 and FIXES.md item 3.
--
-- adce_lifecycle erases governed rows that no purpose can read. It is inside
-- the enforcement model: not a superuser, no BYPASSRLS, owns nothing, and its
-- deletes are filtered by policies rendered from semantics.py (installed by
-- adce.compiler.install, not here). Its password is set by the migration
-- runner from LIFECYCLE_PASSWORD.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'adce_lifecycle') THEN
    CREATE ROLE adce_lifecycle LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
  END IF;
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO adce_lifecycle', current_database());
END
$$;

GRANT USAGE ON SCHEMA app, consent TO adce_lifecycle;

-- DELETE, and SELECT only on the columns a targeted DELETE reads: the primary
-- key, lineage_id and collected_at. PostgreSQL applies SELECT policies to a
-- DELETE whose WHERE clause reads a column, so the role needs a SELECT policy
-- to target anything (DECISIONS.md D1, amended 2026-11-01); the column grant
-- means that even a wrong SELECT policy exposes no personal-data column.
-- No INSERT and no UPDATE on any governed table.
GRANT DELETE ON app.customer, app.account, app.txn, app.loan_application TO adce_lifecycle;
GRANT SELECT (customer_id, lineage_id, collected_at) ON app.customer TO adce_lifecycle;
GRANT SELECT (account_id, lineage_id, collected_at) ON app.account TO adce_lifecycle;
GRANT SELECT (txn_id, lineage_id, collected_at) ON app.txn TO adce_lifecycle;
GRANT SELECT (application_id, lineage_id, collected_at) ON app.loan_application TO adce_lifecycle;

GRANT SELECT ON ALL TABLES IN SCHEMA consent TO adce_lifecycle;
GRANT SELECT, UPDATE ON consent.erasure_task TO adce_lifecycle;
GRANT INSERT ON consent.consent_event TO adce_lifecycle;
GRANT INSERT, UPDATE ON consent.processing_log TO adce_lifecycle;

-- The lifecycle jobs run under pg_cron as adce_lifecycle (the jobs arrive in
-- M4). pg_cron lives only in the database named by cron.database_name, so a
-- database without the extension has nothing to grant; one with it must
-- grant or fail.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_cron') THEN
    GRANT USAGE ON SCHEMA cron TO adce_lifecycle;
    -- A grant the owner may not make is only a warning, so check it landed.
    IF NOT has_schema_privilege('adce_lifecycle', 'cron', 'USAGE') THEN
      RAISE EXCEPTION 'adce_owner cannot grant USAGE on schema cron'
        USING HINT = 'the bootstrap grants it WITH GRANT OPTION on a new volume: run make reset, then make up';
    END IF;
  ELSE
    RAISE NOTICE 'pg_cron not installed in %, no cron grant', current_database();
  END IF;
END
$$;
