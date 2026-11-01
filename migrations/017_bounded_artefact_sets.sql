-- Bounded sets and codes, the database half of SIGNING.md section 6a item 10.
--
-- The schema caps purposes at 32 and categories at 16 per artefact; the
-- predicate reads both sets through EXISTS, and the faithfulness proof may
-- assume them finite and bounded only if no database state can violate the
-- cap (semantics.ASSUMPTIONS). A count across rows is not a CHECK, so it is a
-- constraint trigger. The trigger locks the parent artefact row before
-- counting: under READ COMMITTED two transactions that each saw cap - 1 rows
-- could otherwise both add one. Not SECURITY DEFINER; it runs as whoever
-- writes the set, which is the owner (projection) or the seed's superuser.
--
-- Purpose and category codes are the predicate's string inputs: a purpose
-- code is compared with the session purpose and a category code is written
-- into the policy as a literal. Both are held to the document pattern.
-- PostgreSQL's '$' matches only at the end of the string, unlike Python's.

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM consent.artefact_purpose GROUP BY artefact_id HAVING count(*) > 32)
  OR EXISTS (SELECT 1 FROM consent.artefact_category GROUP BY artefact_id HAVING count(*) > 16)
  THEN
    RAISE EXCEPTION 'an artefact already exceeds 32 purposes or 16 categories; '
                    'the caps cannot be imposed on this database as it stands';
  END IF;
END $$;

CREATE FUNCTION consent.artefact_set_cap() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  cap integer := TG_ARGV[0]::integer;
  members integer;
BEGIN
  PERFORM 1 FROM consent.consent_artefact
   WHERE artefact_id = NEW.artefact_id FOR NO KEY UPDATE;
  EXECUTE format('SELECT count(*) FROM %I.%I WHERE artefact_id = $1',
                 TG_TABLE_SCHEMA, TG_TABLE_NAME)
     INTO members USING NEW.artefact_id;
  IF members > cap THEN
    RAISE EXCEPTION 'artefact % has % rows in %.%, more than %',
                    NEW.artefact_id, members, TG_TABLE_SCHEMA, TG_TABLE_NAME, cap
          USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;

REVOKE ALL ON FUNCTION consent.artefact_set_cap() FROM PUBLIC;

CREATE CONSTRAINT TRIGGER artefact_purpose_at_most_32
  AFTER INSERT OR UPDATE OF artefact_id ON consent.artefact_purpose
  FOR EACH ROW EXECUTE FUNCTION consent.artefact_set_cap('32');

CREATE CONSTRAINT TRIGGER artefact_category_at_most_16
  AFTER INSERT OR UPDATE OF artefact_id ON consent.artefact_category
  FOR EACH ROW EXECUTE FUNCTION consent.artefact_set_cap('16');

ALTER TABLE consent.purpose
  ADD CONSTRAINT purpose_code_format CHECK (purpose_code ~ '^[A-Z_]{1,64}$');
ALTER TABLE consent.data_category
  ADD CONSTRAINT data_category_code_format CHECK (category_code ~ '^[A-Z_]{1,64}$');
