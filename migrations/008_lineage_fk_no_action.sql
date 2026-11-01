-- The composite (artefact_id, lineage_id) foreign keys from migration 007,
-- re-declared with ON DELETE NO ACTION written out (DECISIONS.md D8).
--
-- NO ACTION was already the default, so this changes no behaviour. It is
-- explicit so that nobody "tidies" it into CASCADE: a cascade would delete
-- governed rows whenever an artefact row was deleted, which is a silent
-- erasure path outside adce_lifecycle and outside every policy. Artefact rows
-- are kept permanently (DECISIONS.md D5), so NO ACTION blocks nothing in
-- practice. A test asserts no foreign key from a governed table into the
-- consent schema cascades.
--
-- These keys are also a constraint channel (referential checks bypass row
-- security) and are listed under FEATURES_V2.md F2 class 2.

ALTER TABLE app.customer
  DROP CONSTRAINT customer_lineage_evidence_fkey,
  ADD CONSTRAINT customer_lineage_evidence_fkey FOREIGN KEY (artefact_id, lineage_id)
    REFERENCES consent.consent_artefact (artefact_id, lineage_id) ON DELETE NO ACTION;

ALTER TABLE app.account
  DROP CONSTRAINT account_lineage_evidence_fkey,
  ADD CONSTRAINT account_lineage_evidence_fkey FOREIGN KEY (artefact_id, lineage_id)
    REFERENCES consent.consent_artefact (artefact_id, lineage_id) ON DELETE NO ACTION;

ALTER TABLE app.txn
  DROP CONSTRAINT txn_lineage_evidence_fkey,
  ADD CONSTRAINT txn_lineage_evidence_fkey FOREIGN KEY (artefact_id, lineage_id)
    REFERENCES consent.consent_artefact (artefact_id, lineage_id) ON DELETE NO ACTION;

ALTER TABLE app.loan_application
  DROP CONSTRAINT loan_application_lineage_evidence_fkey,
  ADD CONSTRAINT loan_application_lineage_evidence_fkey FOREIGN KEY (artefact_id, lineage_id)
    REFERENCES consent.consent_artefact (artefact_id, lineage_id) ON DELETE NO ACTION;
