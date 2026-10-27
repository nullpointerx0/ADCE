-- Lifecycle, audit and policy records, DATA_MODEL.md sections 2 and 3.
-- The hash-chain trigger on consent_event arrives with the audit milestone;
-- until then nothing writes to it.

CREATE TYPE consent.event_type AS ENUM
  ('GRANTED','AMENDED','WITHDRAWN','EXPIRED','SUPERSEDED','ERASED',
   'COMPILED','VERIFIED','VERIFICATION_FAILED');

CREATE TABLE consent.consent_event (
  event_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  artefact_id  uuid NOT NULL REFERENCES consent.consent_artefact,
  event_type   consent.event_type NOT NULL,
  actor        text NOT NULL,
  payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
  occurred_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
  prev_hash    char(64) NOT NULL,
  hash         char(64) NOT NULL UNIQUE
);
CREATE INDEX ON consent.consent_event (artefact_id, event_id);

CREATE TYPE consent.task_status AS ENUM ('PENDING','RUNNING','DONE','FAILED');

CREATE TABLE consent.erasure_task (
  task_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  artefact_id  uuid NOT NULL REFERENCES consent.consent_artefact,
  reason       text NOT NULL CHECK (reason IN ('WITHDRAWAL','EXPIRY','DATA_LIFE')),
  queued_at    timestamptz NOT NULL DEFAULT now(),
  due_at       timestamptz NOT NULL,
  started_at   timestamptz,
  completed_at timestamptz,
  rows_erased  integer,
  status       consent.task_status NOT NULL DEFAULT 'PENDING'
);
CREATE INDEX ON consent.erasure_task (status, due_at);

-- retained after erasure; must not identify the principal
CREATE TABLE consent.processing_log (
  log_id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  artefact_digest   char(64) NOT NULL,   -- digest, not the artefact id
  purpose_code      text NOT NULL REFERENCES consent.purpose,
  query_fingerprint text NOT NULL,
  rows_returned     integer NOT NULL,
  logged_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE consent.policy_version (
  policy_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  table_name     text NOT NULL,
  policy_name    text NOT NULL,
  predicate_sql  text NOT NULL,
  policy_ir      jsonb NOT NULL,          -- intermediate representation, see POLICY_COMPILER.md
  generated_from uuid REFERENCES consent.consent_artefact,   -- null for the generic policy
  created_at     timestamptz NOT NULL DEFAULT now(),
  installed      boolean NOT NULL DEFAULT false,
  UNIQUE (table_name, policy_name, created_at)
);

CREATE TABLE consent.verification_result (
  verification_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  policy_id       bigint NOT NULL REFERENCES consent.policy_version,
  outcome         text NOT NULL CHECK (outcome IN ('FAITHFUL','OVER_PERMISSIVE','UNDER_PERMISSIVE','UNKNOWN')),
  counterexample  jsonb,
  solver_ms       integer NOT NULL,
  checked_at      timestamptz NOT NULL DEFAULT now()
);
