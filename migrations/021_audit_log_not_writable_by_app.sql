-- adce_app may not write the audit log (2026-11-20).
--
-- Migration 006 granted INSERT on consent.consent_event to adce_app. Nothing
-- in the application uses it, and nothing should: audit events record consent
-- state changes, which are made by projection and withdrawal (running as the
-- owner) and by the lifecycle worker (adce_lifecycle keeps its own INSERT,
-- migration 010). Until the hash-chain trigger exists (FIXES.md item 7), an
-- application holding INSERT could add rows with any hash it chose. Checked by
-- invariant check 7c.

REVOKE INSERT ON consent.consent_event FROM adce_app;
