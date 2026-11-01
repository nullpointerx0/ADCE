-- Lineage key for supersession, DECISIONS.md D4 and FIXES.md item 1.
--
-- Every artefact in a supersession chain shares the root artefact's id as
-- lineage_id. Governed rows are enforced by lineage_id and keep artefact_id
-- as evidence of what authorised collection, so superseding an artefact
-- narrows or widens access without touching a single governed row.
--
-- Policies are not written here: they are rendered from
-- src/adce/compiler/semantics.py by adce.compiler.install.

-- Consent side. Backfill root-first: a root's lineage is itself, every other
-- artefact inherits from the one it supersedes. The supersedes_id foreign key
-- means no target can be missing; a cycle would leave NULLs and SET NOT NULL
-- below fails loudly rather than guessing.
ALTER TABLE consent.consent_artefact ADD COLUMN lineage_id uuid;

WITH RECURSIVE chain AS (
  SELECT artefact_id, artefact_id AS lineage_id
  FROM consent.consent_artefact
  WHERE supersedes_id IS NULL
  UNION ALL
  SELECT c.artefact_id, chain.lineage_id
  FROM consent.consent_artefact c
  JOIN chain ON c.supersedes_id = chain.artefact_id
)
UPDATE consent.consent_artefact a
SET lineage_id = chain.lineage_id
FROM chain
WHERE chain.artefact_id = a.artefact_id;

ALTER TABLE consent.consent_artefact ALTER COLUMN lineage_id SET NOT NULL;

-- Target of the governed tables' evidence foreign key below.
ALTER TABLE consent.consent_artefact
  ADD CONSTRAINT consent_artefact_artefact_lineage_key UNIQUE (artefact_id, lineage_id);

-- At most one ACTIVE artefact per lineage. Also the enforcement lookup: the
-- policy probes by lineage_id among ACTIVE artefacts, and the INCLUDE columns
-- let that probe be answered from the index alone.
CREATE UNIQUE INDEX consent_artefact_one_active_per_lineage
  ON consent.consent_artefact (lineage_id)
  INCLUDE (artefact_id, consent_start, consent_expiry, data_life_days)
  WHERE status = 'ACTIVE';

-- lineage_id is derived, never chosen: a root's is its own id, a superseding
-- artefact's is inherited. Supplying a different value is an error rather
-- than being silently overwritten. Both columns are immutable afterwards.
CREATE FUNCTION consent.artefact_lineage() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  inherited uuid;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF NEW.lineage_id IS DISTINCT FROM OLD.lineage_id
       OR NEW.supersedes_id IS DISTINCT FROM OLD.supersedes_id THEN
      RAISE EXCEPTION 'lineage_id and supersedes_id of artefact % are immutable', OLD.artefact_id
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;

  IF NEW.supersedes_id IS NULL THEN
    inherited := NEW.artefact_id;
  ELSE
    SELECT a.lineage_id INTO inherited
    FROM consent.consent_artefact a
    WHERE a.artefact_id = NEW.supersedes_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'artefact % supersedes unknown artefact %', NEW.artefact_id, NEW.supersedes_id
        USING ERRCODE = 'foreign_key_violation';
    END IF;
  END IF;

  IF NEW.lineage_id IS NULL THEN
    NEW.lineage_id := inherited;
  ELSIF NEW.lineage_id <> inherited THEN
    RAISE EXCEPTION 'artefact % has lineage_id %, expected %', NEW.artefact_id, NEW.lineage_id, inherited
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;

CREATE TRIGGER consent_artefact_lineage
  BEFORE INSERT OR UPDATE ON consent.consent_artefact
  FOR EACH ROW EXECUTE FUNCTION consent.artefact_lineage();

-- Governed side. The owner is bound by forced RLS and has no UPDATE policy,
-- so a plain backfill would silently update nothing. Forcing is switched off
-- for the backfill and back on straight after. DDL is transactional and the
-- migration runs in one transaction, so no other session ever sees a table
-- unforced, and a failure anywhere rolls forcing back on with everything else.
--
-- Fallback: if the backfill still leaves any row without a lineage (un-forcing
-- did not take effect, or a row's artefact could not be matched), SET NOT NULL
-- fails and the migration refuses loudly rather than continuing.
--
-- This block was edited after 007 was first applied: the one documented
-- exception to append-only migrations (CLAUDE.md, DECISIONS.md D8).
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['customer', 'account', 'txn', 'loan_application'] LOOP
    EXECUTE format('ALTER TABLE app.%I ADD COLUMN lineage_id uuid', t);
    EXECUTE format('ALTER TABLE app.%I NO FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'UPDATE app.%I r SET lineage_id = a.lineage_id'
      ' FROM consent.consent_artefact a WHERE a.artefact_id = r.artefact_id', t);
    EXECUTE format('ALTER TABLE app.%I FORCE ROW LEVEL SECURITY', t);
    BEGIN
      EXECUTE format('ALTER TABLE app.%I ALTER COLUMN lineage_id SET NOT NULL', t);
    EXCEPTION WHEN not_null_violation THEN
      RAISE EXCEPTION 'app.% has rows the lineage backfill did not reach', t
        USING HINT = 'un-forcing row security did not take effect; run make reset, then make up, make migrate and make seed';
    END;
    EXECUTE format('CREATE INDEX %I ON app.%I (lineage_id, collected_at)', t || '_lineage_collected', t);
    -- A row's lineage must be its evidence artefact's lineage, so the
    -- enforcement tag and the evidence tag cannot disagree.
    EXECUTE format(
      'ALTER TABLE app.%I ADD CONSTRAINT %I FOREIGN KEY (artefact_id, lineage_id)'
      ' REFERENCES consent.consent_artefact (artefact_id, lineage_id)',
      t, t || '_lineage_evidence_fkey');
  END LOOP;
END
$$;
