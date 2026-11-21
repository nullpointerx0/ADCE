-- The ingestion role (gate decision G2-10, 2026-11-20; M2 and M4).
--
-- adce_ingest projects verified artefacts and applies verified withdrawals.
-- It is not the owner, not a superuser and cannot bypass row security; it has
-- no access at all to the governed tables in schema app, so it can never read
-- or write personal data. Its password is set by the migration runner from
-- INGEST_PASSWORD.
--
-- What it may do, and why each grant exists:
-- - read the signing registry and reference data, because verification reads
--   keys, issuers and registered codes from the database (SIGNING.md section 3);
-- - read and insert principals and artefacts, and their purpose and category
--   rows, because projection writes them (ARCHITECTURE.md section 3.1);
-- - update only consent_artefact.status, because supersession and withdrawal
--   change status and nothing else (lineage_id and supersedes_id are frozen by
--   the lineage trigger);
-- - insert audit events and erasure tasks, because withdrawal writes both in
--   its transaction (PRD FR4.1). No UPDATE or DELETE on consent_event, for any
--   role but the owner (CLAUDE.md invariant 6).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'adce_ingest') THEN
    CREATE ROLE adce_ingest LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
  END IF;
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO adce_ingest', current_database());
END
$$;

GRANT USAGE ON SCHEMA consent TO adce_ingest;

GRANT SELECT ON consent.consent_manager, consent.data_fiduciary, consent.purpose,
                consent.data_category TO adce_ingest;
GRANT SELECT, INSERT ON consent.data_principal, consent.consent_artefact,
                        consent.artefact_purpose, consent.artefact_category TO adce_ingest;
GRANT UPDATE (status) ON consent.consent_artefact TO adce_ingest;
GRANT INSERT ON consent.consent_event TO adce_ingest;
GRANT SELECT, INSERT ON consent.erasure_task TO adce_ingest;

-- Fail closed on the A5b route for the new role too (migration 011): it must
-- not be able to change a setting inside a statement.
DO $$
BEGIN
  IF has_function_privilege('adce_ingest', 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE') THEN
    RAISE EXCEPTION 'set_config is executable by adce_ingest in %', current_database()
      USING HINT = 'the bootstrap revokes it from PUBLIC on a new volume: run make reset, then make up';
  END IF;
END
$$;
