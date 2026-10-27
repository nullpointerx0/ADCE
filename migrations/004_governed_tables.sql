-- Governed application schema (lending reference app), DATA_MODEL.md section 4.

CREATE TABLE app.customer (
  customer_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  principal_id uuid NOT NULL REFERENCES consent.data_principal,
  full_name    text NOT NULL,
  phone        text NOT NULL,
  artefact_id  uuid NOT NULL REFERENCES consent.consent_artefact,
  collected_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.account (
  account_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  customer_id  bigint NOT NULL REFERENCES app.customer,
  account_type text NOT NULL,
  opened_on    date NOT NULL,
  artefact_id  uuid NOT NULL REFERENCES consent.consent_artefact,
  collected_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.txn (
  txn_id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  account_id        bigint NOT NULL REFERENCES app.account,
  amount            numeric(14,2) NOT NULL,
  txn_time          timestamptz NOT NULL,
  merchant_category text NOT NULL,
  artefact_id       uuid NOT NULL REFERENCES consent.consent_artefact,
  collected_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.loan_application (
  application_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  customer_id      bigint NOT NULL REFERENCES app.customer,
  amount_requested numeric(14,2) NOT NULL,
  status           text NOT NULL,
  artefact_id      uuid NOT NULL REFERENCES consent.consent_artefact,
  collected_at     timestamptz NOT NULL DEFAULT now()
);

-- Every governed table is indexed on (artefact_id, collected_at): artefact_id
-- leads because the policy probes by it, and collected_at is the other
-- row column the policy reads (data life). DATA_MODEL.md lists only
-- app.txn (artefact_id); the composite serves the same lookups.
CREATE INDEX ON app.customer (artefact_id, collected_at);
CREATE INDEX ON app.account (artefact_id, collected_at);
CREATE INDEX ON app.txn (artefact_id, collected_at);
CREATE INDEX ON app.loan_application (artefact_id, collected_at);

CREATE INDEX ON app.txn (account_id, txn_time);
CREATE INDEX ON app.account (customer_id);
CREATE INDEX ON app.loan_application (customer_id);
