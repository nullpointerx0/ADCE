-- Runs as adce_owner. adce_owner itself, pg_cron and pgcrypto are created by
-- the container bootstrap because they need superuser.

-- The application role. Owns nothing, is not a superuser, cannot bypass RLS.
-- Its password is set by the migration runner from APP_PASSWORD, so that no
-- credential is written into a migration file.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'adce_app') THEN
    CREATE ROLE adce_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
  END IF;
END
$$;

DO $$
BEGIN
  EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO adce_app', current_database());
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA consent;
CREATE SCHEMA app;
