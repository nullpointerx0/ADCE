-- One definition of content_digest (docs/SIGNING.md section 6a item 5).
--
-- Migration 002 declared the column with the inline comment "sha256 of
-- canonical raw document". That was never the definition: the digest is the
-- sha256 of the signing input, "adce-v1:" || docType || ":" || JCS(document
-- without its signature), so a re-signed identical artefact is a duplicate
-- rather than a conflict (ES256 signatures are randomised) and reordered
-- members give the same digest (vector V5). An applied migration is never
-- edited, so the definition is recorded on the column itself instead.

COMMENT ON COLUMN consent.consent_artefact.content_digest IS
  'sha256 (hex) of the signing input: "adce-v1:" || docType || ":" || JCS(document without "signature"). SIGNING.md section 6a item 5. Supersedes the inline comment in migration 002.';
