-- The expiry and data-life sweep (PRD FR4.3, FR4.4; DECISIONS.md D5 as amended 2026-11-21).
--
-- consent.lifecycle_sweep() deletes every governed row that no purpose can
-- read any more: rows of withdrawn lineages, of lineages whose consent window
-- has ended, and rows past their data life. It is SECURITY INVOKER and is
-- granted to adce_lifecycle only, so it runs with that role's rights: its
-- SELECT and DELETE are filtered by the erasable policies rendered from
-- semantics.py, and it reads only each row's key and lineage_id. It cannot
-- delete a row any purpose can still read, whatever this function says.
--
-- Order: children before parents (txn, loan_application, account, customer),
-- because the foreign keys between governed tables are NO ACTION. A parent
-- whose rows are erasable can still have children in another lineage that are
-- not (an unclosed graph: the parent's consent ended, a child's did not). Such
-- a parent is kept, never forced, and counted as retained; it is deleted by a
-- later sweep once its children are gone. Each row is deleted in its own
-- subtransaction so one retained parent does not stop the rest.
--
-- The sweep records one ERASED event per lineage it touched, against the
-- lineage's root artefact, with counts only. It holds no pepper, so it writes
-- no row digests; the erasure worker, which runs outside the database and
-- holds the pepper, writes those for the withdrawals it erases.
--
-- pg_cron runs jobs as adce_lifecycle (verified 2026-11-21, DECISIONS.md D5).
-- The job is scheduled by `python -m adce.lifecycle.sweep --schedule`, not
-- here: a job runs as the role that schedules it.

CREATE FUNCTION consent.lifecycle_sweep() RETURNS TABLE (erased integer, retained integer)
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  t text;
  key text;
  r record;
  per_lineage jsonb := '{}'::jsonb;
  total_erased integer := 0;
  total_retained integer := 0;
  l text;
BEGIN
  FOREACH t IN ARRAY ARRAY['txn', 'loan_application', 'account', 'customer'] LOOP
    key := CASE t WHEN 'txn' THEN 'txn_id' WHEN 'loan_application' THEN 'application_id'
                  WHEN 'account' THEN 'account_id' ELSE 'customer_id' END;
    FOR r IN EXECUTE format('SELECT %I AS k, lineage_id::text AS lineage FROM app.%I', key, t) LOOP
      IF NOT per_lineage ? r.lineage THEN  -- jsonb_set creates no missing parent key
        per_lineage := per_lineage || jsonb_build_object(r.lineage, '{}'::jsonb);
      END IF;
      BEGIN
        EXECUTE format('DELETE FROM app.%I WHERE %I = $1', t, key) USING r.k;
        total_erased := total_erased + 1;
        per_lineage := jsonb_set(per_lineage, ARRAY[r.lineage, t],
          to_jsonb(coalesce((per_lineage #>> ARRAY[r.lineage, t])::int, 0) + 1), true);
      EXCEPTION WHEN foreign_key_violation THEN
        total_retained := total_retained + 1;
        per_lineage := jsonb_set(per_lineage, ARRAY[r.lineage, 'retained'],
          to_jsonb(coalesce((per_lineage #>> ARRAY[r.lineage, 'retained'])::int, 0) + 1), true);
      END;
    END LOOP;
  END LOOP;
  FOR l IN SELECT jsonb_object_keys(per_lineage) LOOP
    INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload)
    VALUES (l::uuid, 'ERASED', 'lifecycle-sweep',
            jsonb_build_object('reason', 'SWEEP', 'lineage', l, 'rows', per_lineage -> l));
  END LOOP;
  RETURN QUERY SELECT total_erased, total_retained;
END
$$;

REVOKE ALL ON FUNCTION consent.lifecycle_sweep() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION consent.lifecycle_sweep() TO adce_lifecycle;
