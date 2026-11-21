-- F5: every column the auditor's policy reads is indexed (CLAUDE.md: a predicate's columns are indexed in the change
-- that adds the predicate). Covering indexes for the three history lookups; they replace the narrower ones of 030.
DROP INDEX consent.artefact_purpose_history_lookup;
DROP INDEX consent.artefact_category_history_lookup;
CREATE INDEX consent_artefact_history_policy ON consent.consent_artefact_history (lineage_id, sys_from, sys_to)
  INCLUDE (artefact_id, status, consent_start, consent_expiry, data_life_days);
CREATE INDEX artefact_purpose_history_policy ON consent.artefact_purpose_history (artefact_id, purpose_code, sys_from, sys_to);
CREATE INDEX artefact_category_history_policy ON consent.artefact_category_history (artefact_id, category_code, sys_from, sys_to);
