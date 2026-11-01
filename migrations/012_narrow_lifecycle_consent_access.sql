-- adce_lifecycle reads only the consent state its erasable predicate needs
-- (DECISIONS.md D1 and D5, 2026-11-01). Migration 010 granted it SELECT on
-- every consent table, which included data_principal.cm_handle, a personal
-- identifier. It now has no access to data_principal at all.
--
-- Planned widening, M4 (DECISIONS.md D5): SELECT and UPDATE on
-- data_principal.cm_handle only, column-scoped, for the erasure-time HMAC
-- rewrite. Table category access arrives with FIXES.md item 5.

REVOKE SELECT ON ALL TABLES IN SCHEMA consent FROM adce_lifecycle;

GRANT SELECT (artefact_id, lineage_id, status, consent_start, consent_expiry, data_life_days)
  ON consent.consent_artefact TO adce_lifecycle;
GRANT SELECT ON consent.artefact_purpose, consent.artefact_category TO adce_lifecycle;
-- erasure_task lost SELECT with the revoke above; consent_event INSERT and
-- processing_log INSERT, UPDATE are untouched.
GRANT SELECT, UPDATE ON consent.erasure_task TO adce_lifecycle;
