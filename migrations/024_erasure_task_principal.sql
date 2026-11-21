-- What the erasure worker needs to pseudonymise a principal, and nothing more
-- (DECISIONS.md D5, amended 2026-11-21, gate decision G2-15).
--
-- adce_ingest records the principal's id in the erasure task it writes at
-- withdrawal, so the worker never reads consent_artefact.principal_id. To
-- replace the handle it runs UPDATE consent.data_principal SET cm_handle = ...
-- WHERE principal_id = ...: the SET expression reads cm_handle and the WHERE
-- reads principal_id, and PostgreSQL requires SELECT on every column read, so
-- the role gets SELECT on exactly those two columns and UPDATE on cm_handle,
-- column-scoped, and nothing else on the table. principal_id is an internal
-- key, not personal data. Invariant tests pin the column list.

ALTER TABLE consent.erasure_task ADD COLUMN principal_id uuid REFERENCES consent.data_principal;

GRANT SELECT (principal_id, cm_handle) ON consent.data_principal TO adce_lifecycle;
GRANT UPDATE (cm_handle) ON consent.data_principal TO adce_lifecycle;
