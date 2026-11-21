-- F5 (FEATURES_V2.md): a bitemporal history of artefact state, and the role that reads the past.
--
-- System time: ``sys_from`` and ``sys_to`` say when the database held a version, kept by triggers; a version still
-- held has ``sys_to`` NULL (not 'infinity': the verifier models time as integers and NULL is something it can reason
-- about exactly). Application time is the artefact's own consent window (consent_start, consent_expiry), which each
-- version carries, so the table is genuinely bitemporal. ``sys_from`` is the trigger's clock_timestamp(), taken just
-- before the transaction commits: an instant within that sliver of a change is ambiguous, and a change's whole
-- transaction time is not a single instant.
--
-- Three tables, because a supersession that narrows purposes changes the purpose and category rows, not the artefact row.
-- Only the columns the read predicate uses are kept. The triggers are SECURITY DEFINER with a fixed search_path, so the
-- roles that change artefacts need no grant on the history.
--
-- History starts at this migration. An artefact that is ACTIVE now has been ACTIVE since it was ingested (state only moves
-- forward), so it is back-dated to ``ingested_at``; one that has already left ACTIVE has a transition time that is not
-- recorded anywhere, so its one version starts now and an earlier instant finds no version: refused, never guessed.
CREATE TABLE consent.consent_artefact_history (
  history_id     bigserial PRIMARY KEY,
  artefact_id    uuid NOT NULL,
  lineage_id     uuid NOT NULL,
  status         consent.artefact_status NOT NULL,
  consent_start  timestamptz NOT NULL,
  consent_expiry timestamptz NOT NULL,
  data_life_days integer NOT NULL,
  sys_from       timestamptz NOT NULL,
  sys_to         timestamptz,
  CHECK (sys_to IS NULL OR sys_to >= sys_from)
);
CREATE INDEX consent_artefact_history_lineage ON consent.consent_artefact_history (lineage_id, sys_from);
CREATE INDEX consent_artefact_history_artefact ON consent.consent_artefact_history (artefact_id, sys_from);
CREATE UNIQUE INDEX consent_artefact_history_one_open ON consent.consent_artefact_history (artefact_id) WHERE sys_to IS NULL;

CREATE TABLE consent.artefact_purpose_history (
  history_id   bigserial PRIMARY KEY,
  artefact_id  uuid NOT NULL,
  purpose_code text NOT NULL,
  sys_from     timestamptz NOT NULL,
  sys_to       timestamptz,
  CHECK (sys_to IS NULL OR sys_to >= sys_from)
);
CREATE INDEX artefact_purpose_history_lookup ON consent.artefact_purpose_history (artefact_id, purpose_code, sys_from);
CREATE UNIQUE INDEX artefact_purpose_history_one_open ON consent.artefact_purpose_history (artefact_id, purpose_code) WHERE sys_to IS NULL;

CREATE TABLE consent.artefact_category_history (
  history_id    bigserial PRIMARY KEY,
  artefact_id   uuid NOT NULL,
  category_code text NOT NULL,
  sys_from      timestamptz NOT NULL,
  sys_to        timestamptz,
  CHECK (sys_to IS NULL OR sys_to >= sys_from)
);
CREATE INDEX artefact_category_history_lookup ON consent.artefact_category_history (artefact_id, category_code, sys_from);
CREATE UNIQUE INDEX artefact_category_history_one_open ON consent.artefact_category_history (artefact_id, category_code) WHERE sys_to IS NULL;

REVOKE ALL ON consent.consent_artefact_history, consent.artefact_purpose_history, consent.artefact_category_history FROM PUBLIC;
REVOKE ALL ON SEQUENCE consent.consent_artefact_history_history_id_seq, consent.artefact_purpose_history_history_id_seq,
                       consent.artefact_category_history_history_id_seq FROM PUBLIC;

-- The artefact: close the open version and open a new one when a column the predicate reads changed.
CREATE FUNCTION consent.fn_artefact_history() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  moment timestamptz := clock_timestamp();
BEGIN
  IF TG_OP IN ('UPDATE', 'DELETE') THEN
    IF TG_OP = 'DELETE' OR (OLD.lineage_id, OLD.status, OLD.consent_start, OLD.consent_expiry, OLD.data_life_days)
       IS DISTINCT FROM (NEW.lineage_id, NEW.status, NEW.consent_start, NEW.consent_expiry, NEW.data_life_days) THEN
      UPDATE consent.consent_artefact_history SET sys_to = moment WHERE artefact_id = OLD.artefact_id AND sys_to IS NULL;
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
CREATE FUNCTION consent.fn_purpose_history() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  moment timestamptz := clock_timestamp();
BEGIN
  IF TG_OP IN ('UPDATE', 'DELETE') THEN
    UPDATE consent.artefact_purpose_history SET sys_to = moment
    WHERE artefact_id = OLD.artefact_id AND purpose_code = OLD.purpose_code AND sys_to IS NULL;
  END IF;
  IF TG_OP IN ('INSERT', 'UPDATE') THEN
    INSERT INTO consent.artefact_purpose_history (artefact_id, purpose_code, sys_from) VALUES (NEW.artefact_id, NEW.purpose_code, moment);
    RETURN NEW;
  END IF;
  RETURN OLD;
END
$$;

CREATE FUNCTION consent.fn_category_history() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  moment timestamptz := clock_timestamp();
BEGIN
  IF TG_OP IN ('UPDATE', 'DELETE') THEN
    UPDATE consent.artefact_category_history SET sys_to = moment
    WHERE artefact_id = OLD.artefact_id AND category_code = OLD.category_code AND sys_to IS NULL;
  END IF;
  IF TG_OP IN ('INSERT', 'UPDATE') THEN
    INSERT INTO consent.artefact_category_history (artefact_id, category_code, sys_from) VALUES (NEW.artefact_id, NEW.category_code, moment);
    RETURN NEW;
  END IF;
  RETURN OLD;
END
$$;

REVOKE ALL ON FUNCTION consent.fn_artefact_history(), consent.fn_purpose_history(), consent.fn_category_history() FROM PUBLIC;

CREATE TRIGGER consent_artefact_history AFTER INSERT OR UPDATE OR DELETE ON consent.consent_artefact
  FOR EACH ROW EXECUTE FUNCTION consent.fn_artefact_history();
CREATE TRIGGER artefact_purpose_history AFTER INSERT OR UPDATE OR DELETE ON consent.artefact_purpose
  FOR EACH ROW EXECUTE FUNCTION consent.fn_purpose_history();
CREATE TRIGGER artefact_category_history AFTER INSERT OR UPDATE OR DELETE ON consent.artefact_category
  FOR EACH ROW EXECUTE FUNCTION consent.fn_category_history();

-- Back-fill (see the header for what it can and cannot say).
INSERT INTO consent.consent_artefact_history (artefact_id, lineage_id, status, consent_start, consent_expiry, data_life_days, sys_from)
SELECT artefact_id, lineage_id, status, consent_start, consent_expiry, data_life_days,
       CASE WHEN status = 'ACTIVE' THEN least(ingested_at, clock_timestamp()) ELSE clock_timestamp() END
FROM consent.consent_artefact;
INSERT INTO consent.artefact_purpose_history (artefact_id, purpose_code, sys_from)
SELECT p.artefact_id, p.purpose_code, h.sys_from
FROM consent.artefact_purpose p JOIN consent.consent_artefact_history h ON h.artefact_id = p.artefact_id AND h.sys_to IS NULL;
INSERT INTO consent.artefact_category_history (artefact_id, category_code, sys_from)
SELECT c.artefact_id, c.category_code, h.sys_from
FROM consent.artefact_category c JOIN consent.consent_artefact_history h ON h.artefact_id = c.artefact_id AND h.sys_to IS NULL;

-- The auditor: SELECT only, on the governed tables (through its own row policy, installed with the others) and the
-- histories. No write privilege anywhere; no BYPASSRLS. Its password is set by the migration runner from AUDITOR_PASSWORD.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'adce_auditor') THEN
    CREATE ROLE adce_auditor LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
  END IF;
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO adce_auditor', current_database());
END
$$;
GRANT USAGE ON SCHEMA consent, app TO adce_auditor;
GRANT SELECT ON app.customer, app.account, app.txn, app.loan_application TO adce_auditor;
GRANT SELECT ON consent.consent_artefact_history, consent.artefact_purpose_history, consent.artefact_category_history,
                consent.table_category TO adce_auditor;

DO $$
BEGIN
  IF has_function_privilege('adce_auditor', 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE') THEN
    RAISE EXCEPTION 'set_config is executable by adce_auditor in %', current_database()
      USING HINT = 'the bootstrap revokes it from PUBLIC on a new volume: run make reset, then make up';
  END IF;
END
$$;
