-- Consent schema, DATA_MODEL.md section 1.

CREATE TABLE consent.data_principal (
  principal_id   uuid PRIMARY KEY,
  cm_handle      text NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (cm_handle)
);

CREATE TABLE consent.consent_manager (
  cm_id            uuid PRIMARY KEY,
  name             text NOT NULL,
  registration_no  text NOT NULL UNIQUE,
  public_key_pem   text NOT NULL,
  registered_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE consent.data_fiduciary (
  fiduciary_id   uuid PRIMARY KEY,
  name           text NOT NULL,
  is_significant boolean NOT NULL DEFAULT false
);

-- purpose_code <> '': a purpose set with set_config(..., true) reads back as ''
-- (not NULL) on a reused connection after its transaction ends. Fail closed
-- then relies on no purpose having the empty code, so it is made impossible.
CREATE TABLE consent.purpose (
  purpose_code    text PRIMARY KEY CHECK (purpose_code <> ''),
  description     text NOT NULL,
  retention_days  integer NOT NULL CHECK (retention_days > 0)
);

CREATE TABLE consent.data_category (
  category_code  text PRIMARY KEY,
  description    text NOT NULL,
  is_sensitive   boolean NOT NULL DEFAULT false
);

CREATE TYPE consent.artefact_status AS ENUM ('ACTIVE','WITHDRAWN','EXPIRED','SUPERSEDED');

CREATE TABLE consent.consent_artefact (
  artefact_id      uuid PRIMARY KEY,
  principal_id     uuid NOT NULL REFERENCES consent.data_principal,
  fiduciary_id     uuid NOT NULL REFERENCES consent.data_fiduciary,
  cm_id            uuid NOT NULL REFERENCES consent.consent_manager,
  consent_start    timestamptz NOT NULL,
  consent_expiry   timestamptz NOT NULL,
  data_life_days   integer NOT NULL CHECK (data_life_days > 0),
  status           consent.artefact_status NOT NULL DEFAULT 'ACTIVE',
  supersedes_id    uuid REFERENCES consent.consent_artefact,
  source_doc_id    text NOT NULL,          -- MongoDB _id, traceability
  content_digest   char(64) NOT NULL,      -- sha256 of canonical raw document
  ingested_at      timestamptz NOT NULL DEFAULT now(),
  CHECK (consent_expiry > consent_start)
);

CREATE TABLE consent.artefact_purpose (
  artefact_id  uuid REFERENCES consent.consent_artefact ON DELETE CASCADE,
  purpose_code text REFERENCES consent.purpose,
  PRIMARY KEY (artefact_id, purpose_code)
);

CREATE TABLE consent.artefact_category (
  artefact_id   uuid REFERENCES consent.consent_artefact ON DELETE CASCADE,
  category_code text REFERENCES consent.data_category,
  PRIMARY KEY (artefact_id, category_code)
);

-- Enforcement-path indexes.
-- Departure from DATA_MODEL.md: the (artefact_id, status) index also INCLUDEs
-- the other artefact columns the policy reads, so the policy subquery can be
-- answered from the index alone and every policy-referenced column is covered
-- by an index (TESTING.md section 3, check 6).
CREATE INDEX ON consent.consent_artefact (artefact_id, status)
  INCLUDE (consent_start, consent_expiry, data_life_days);
CREATE INDEX ON consent.consent_artefact (status, consent_expiry);
CREATE INDEX ON consent.consent_artefact (principal_id);
-- artefact_purpose primary key already covers (artefact_id, purpose_code)
