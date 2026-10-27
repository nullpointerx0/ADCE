-- Forced row-level security on every governed table, DATA_MODEL.md section 7.
--
-- These are the hand-written reference policies. The compiler replaces them
-- with generated, verified policies of the same shape.
--
-- Not yet present: the category guard (POLICY_COMPILER.md section 2,
-- condition 6). Which category each governed table belongs to is not yet
-- specified, so it is left to the enforcement milestone rather than guessed.
--
-- Policies are FOR SELECT TO adce_app only. Under FORCE, every other role
-- and every other command (including INSERT by the owner) matches no policy
-- and is denied, which is the fail-closed default.

ALTER TABLE app.customer ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.customer FORCE ROW LEVEL SECURITY;

CREATE POLICY customer_consent ON app.customer
FOR SELECT TO adce_app
USING (
  EXISTS (
    SELECT 1
    FROM consent.consent_artefact a
    JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id
    WHERE a.artefact_id = app.customer.artefact_id
      AND a.status = 'ACTIVE'
      AND now() >= a.consent_start
      AND now() <  a.consent_expiry
      AND app.customer.collected_at + make_interval(days => a.data_life_days) > now()
      AND ap.purpose_code = current_setting('app.purpose', true)
  )
);

ALTER TABLE app.account ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.account FORCE ROW LEVEL SECURITY;

CREATE POLICY account_consent ON app.account
FOR SELECT TO adce_app
USING (
  EXISTS (
    SELECT 1
    FROM consent.consent_artefact a
    JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id
    WHERE a.artefact_id = app.account.artefact_id
      AND a.status = 'ACTIVE'
      AND now() >= a.consent_start
      AND now() <  a.consent_expiry
      AND app.account.collected_at + make_interval(days => a.data_life_days) > now()
      AND ap.purpose_code = current_setting('app.purpose', true)
  )
);

ALTER TABLE app.txn ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.txn FORCE ROW LEVEL SECURITY;

CREATE POLICY txn_consent ON app.txn
FOR SELECT TO adce_app
USING (
  EXISTS (
    SELECT 1
    FROM consent.consent_artefact a
    JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id
    WHERE a.artefact_id = app.txn.artefact_id
      AND a.status = 'ACTIVE'
      AND now() >= a.consent_start
      AND now() <  a.consent_expiry
      AND app.txn.collected_at + make_interval(days => a.data_life_days) > now()
      AND ap.purpose_code = current_setting('app.purpose', true)
  )
);

ALTER TABLE app.loan_application ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.loan_application FORCE ROW LEVEL SECURITY;

CREATE POLICY loan_application_consent ON app.loan_application
FOR SELECT TO adce_app
USING (
  EXISTS (
    SELECT 1
    FROM consent.consent_artefact a
    JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id
    WHERE a.artefact_id = app.loan_application.artefact_id
      AND a.status = 'ACTIVE'
      AND now() >= a.consent_start
      AND now() <  a.consent_expiry
      AND app.loan_application.collected_at + make_interval(days => a.data_life_days) > now()
      AND ap.purpose_code = current_setting('app.purpose', true)
  )
);
