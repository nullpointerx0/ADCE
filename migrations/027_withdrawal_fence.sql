-- F1 (FEATURES_V2.md): the withdrawal fence, and the role that acts on it.
--
-- A withdrawal leaves a fence row: which artefact and lineage, the clock, and the withdrawing
-- transaction's id. The fence worker (src/adce/lifecycle/fence_worker.py), running as
-- adce_fence, reads the fences, finds adce_app sessions whose snapshot is at least as old as
-- that transaction (backend_xmin), and cancels or terminates them. Those are the sessions that
-- cannot see the withdrawal; mechanism 1 (a conjunct in the policies) bounds what they read,
-- the worker bounds the sessions themselves.
--
-- adce_fence is outside the data path: no access to any governed or consent table but the
-- fence table (to read fences and mark them done) and INSERT on the audit log (to record
-- FENCED). pg_signal_backend and pg_read_all_stats cannot be granted by the owner, so the
-- grants are made by `python -m adce.lifecycle.fence_worker provision` (make migrate runs it)
-- as the bootstrap superuser, the way the seed loader and the anchor store's admin are used.
-- Its password is set by the migration runner from FENCE_PASSWORD.
--
-- The fence row is written by a trigger on the artefact's status, so every path that
-- withdraws an artefact fences it, the ingestion route included.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'adce_fence') THEN
    CREATE ROLE adce_fence LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
  END IF;
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO adce_fence', current_database());
END
$$;

CREATE TABLE consent.withdrawal_fence (
  fence_id          bigserial PRIMARY KEY,
  artefact_id       uuid NOT NULL,   -- no foreign key: a fence outlives nothing, and test and seed cleanup delete artefacts
  lineage_id        uuid NOT NULL,
  fenced_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
  fence_xid         xid8 NOT NULL,
  decided           jsonb,           -- the sessions chosen, [{pid, backendStart}], written with their FENCED events
  processed_at      timestamptz,
  sessions_seen     integer,
  sessions_actioned integer,
  action            text CHECK (action IN ('cancel', 'terminate'))
);
CREATE INDEX withdrawal_fence_unprocessed ON consent.withdrawal_fence (fence_id) WHERE processed_at IS NULL;

REVOKE ALL ON consent.withdrawal_fence FROM PUBLIC;
REVOKE ALL ON SEQUENCE consent.withdrawal_fence_fence_id_seq FROM PUBLIC;

GRANT USAGE ON SCHEMA consent TO adce_fence;
GRANT SELECT ON consent.withdrawal_fence TO adce_fence;
GRANT UPDATE (decided, processed_at, sessions_seen, sessions_actioned, action)
  ON consent.withdrawal_fence TO adce_fence;
GRANT INSERT ON consent.consent_event TO adce_fence;

CREATE FUNCTION consent.withdrawal_fence_insert() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  INSERT INTO consent.withdrawal_fence (artefact_id, lineage_id, fence_xid)
  VALUES (NEW.artefact_id, NEW.lineage_id, pg_current_xact_id());
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION consent.withdrawal_fence_insert() FROM PUBLIC;

CREATE TRIGGER consent_artefact_withdrawal_fence
  AFTER UPDATE OF status ON consent.consent_artefact
  FOR EACH ROW
  WHEN (NEW.status = 'WITHDRAWN' AND OLD.status IS DISTINCT FROM 'WITHDRAWN')
  EXECUTE FUNCTION consent.withdrawal_fence_insert();

-- Fail closed on the A5b route for the new role too (migration 011).
DO $$
BEGIN
  IF has_function_privilege('adce_fence', 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE') THEN
    RAISE EXCEPTION 'set_config is executable by adce_fence in %', current_database()
      USING HINT = 'the bootstrap revokes it from PUBLIC on a new volume: run make reset, then make up';
  END IF;
END
$$;
