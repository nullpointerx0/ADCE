-- A backward step of the database clock no longer refuses a consent change (docs/DECISIONS.md D13).
--
-- The history triggers of migration 030 closed a version at clock_timestamp(). When the clock had stepped back past that
-- version's own sys_from, the check sys_to >= sys_from refused the change, and a withdrawal rolled back with the consent
-- still ACTIVE.
--
-- A version now closes at the later of the clock and its own sys_from, and its successor starts at that same instant. In
-- the ordinary case this is the clock, as before. After a backward step the old version is empty (sys_from = sys_to), so
-- no instant finds it, and the check constraint stays as it was.
--
-- greatest() ignores NULL, so a row with no open version is stamped with the clock. CREATE OR REPLACE keeps the owner, the
-- triggers and the revoked EXECUTE; SECURITY DEFINER and search_path are restated because it would otherwise reset them.
CREATE OR REPLACE FUNCTION consent.fn_artefact_history() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  moment timestamptz := clock_timestamp();
  closed timestamptz;
BEGIN
  IF TG_OP IN ('UPDATE', 'DELETE') THEN
    IF TG_OP = 'DELETE' OR (OLD.lineage_id, OLD.status, OLD.consent_start, OLD.consent_expiry, OLD.data_life_days)
       IS DISTINCT FROM (NEW.lineage_id, NEW.status, NEW.consent_start, NEW.consent_expiry, NEW.data_life_days) THEN
      UPDATE consent.consent_artefact_history SET sys_to = greatest(moment, sys_from)
      WHERE artefact_id = OLD.artefact_id AND sys_to IS NULL RETURNING sys_to INTO closed;
      moment := greatest(moment, closed);
    ELSE
      RETURN NEW;
    END IF;
  END IF;
  IF TG_OP IN ('INSERT', 'UPDATE') THEN
    INSERT INTO consent.consent_artefact_history (artefact_id, lineage_id, status, consent_start, consent_expiry, data_life_days, sys_from)
    VALUES (NEW.artefact_id, NEW.lineage_id, NEW.status, NEW.consent_start, NEW.consent_expiry, NEW.data_life_days, moment);
    RETURN NEW;
  END IF;
  RETURN OLD;
END
$$;

-- Purpose and category rows: a row is a version from its insert to its delete.
CREATE OR REPLACE FUNCTION consent.fn_purpose_history() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  moment timestamptz := clock_timestamp();
  closed timestamptz;
BEGIN
  IF TG_OP IN ('UPDATE', 'DELETE') THEN
    UPDATE consent.artefact_purpose_history SET sys_to = greatest(moment, sys_from)
    WHERE artefact_id = OLD.artefact_id AND purpose_code = OLD.purpose_code AND sys_to IS NULL RETURNING sys_to INTO closed;
    moment := greatest(moment, closed);
  END IF;
  IF TG_OP IN ('INSERT', 'UPDATE') THEN
    INSERT INTO consent.artefact_purpose_history (artefact_id, purpose_code, sys_from) VALUES (NEW.artefact_id, NEW.purpose_code, moment);
    RETURN NEW;
  END IF;
  RETURN OLD;
END
$$;

CREATE OR REPLACE FUNCTION consent.fn_category_history() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  moment timestamptz := clock_timestamp();
  closed timestamptz;
BEGIN
  IF TG_OP IN ('UPDATE', 'DELETE') THEN
    UPDATE consent.artefact_category_history SET sys_to = greatest(moment, sys_from)
    WHERE artefact_id = OLD.artefact_id AND category_code = OLD.category_code AND sys_to IS NULL RETURNING sys_to INTO closed;
    moment := greatest(moment, closed);
  END IF;
  IF TG_OP IN ('INSERT', 'UPDATE') THEN
    INSERT INTO consent.artefact_category_history (artefact_id, category_code, sys_from) VALUES (NEW.artefact_id, NEW.category_code, moment);
    RETURN NEW;
  END IF;
  RETURN OLD;
END
$$;
