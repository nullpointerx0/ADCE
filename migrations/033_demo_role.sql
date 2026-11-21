-- The role behind the demo page's "Ask it yourself" box (Part A, 2026-11-21).
--
-- adce_demo runs SQL a visitor typed. It has exactly adce_app's grants and the same row-level
-- security policies, and nothing more, by being a member of adce_app that inherits its privileges
-- but may not SET ROLE to it (PostgreSQL 16 membership options: INHERIT TRUE, SET FALSE). A policy
-- written TO adce_app applies to a member of adce_app, so adce_demo is filtered by the same
-- policies the verifier proves. It owns nothing, is not a superuser, cannot bypass row security,
-- cannot create objects, and cannot call set_config (revoked from PUBLIC by the bootstrap, as for
-- every runtime role; migration 011). Its password is set by the migration runner from
-- DEMO_PASSWORD.
--
-- It is separate from adce_app so that the page can say which role ran the visitor's statement and
-- so that the fence worker, the audit and the application keep their own identity: nothing the
-- application does runs as adce_demo.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'adce_demo') THEN
    CREATE ROLE adce_demo LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE INHERIT;
  END IF;
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO adce_demo', current_database());
END
$$;

GRANT adce_app TO adce_demo WITH INHERIT TRUE, SET FALSE;

DO $$
BEGIN
  IF has_function_privilege('adce_demo', 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE') THEN
    RAISE EXCEPTION 'set_config is executable by adce_demo in %', current_database()
      USING HINT = 'the bootstrap revokes it from PUBLIC on a new volume: run make reset, then make up';
  END IF;
  IF has_schema_privilege('adce_demo', 'public', 'CREATE') OR has_database_privilege('adce_demo', current_database(), 'CREATE')
     OR has_database_privilege('adce_demo', current_database(), 'TEMPORARY') THEN
    RAISE EXCEPTION 'adce_demo can create objects in %', current_database();
  END IF;
  IF has_table_privilege('adce_demo', 'consent.consent_event', 'UPDATE')
     OR has_table_privilege('adce_demo', 'consent.consent_event', 'DELETE') THEN
    RAISE EXCEPTION 'adce_demo can change the audit log in %', current_database();
  END IF;
END
$$;
