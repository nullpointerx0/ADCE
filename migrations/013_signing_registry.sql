-- Signing registry, docs/SIGNING.md section 4 and DECISIONS.md D3.
--
-- The verification algorithm comes from here, never from the document. The
-- key's validity window is checked against the document's consentStart
-- (artefacts) or issuedAt (withdrawals); a document outside it is
-- SIGNATURE_INVALID. Existing rows take the column defaults, so their
-- validity starts at the moment this runs: set key_valid_from explicitly
-- for any Consent Manager whose documents predate it (the seed does).

ALTER TABLE consent.consent_manager
  ADD COLUMN sig_alg TEXT NOT NULL DEFAULT 'RS256'
    CHECK (sig_alg IN ('RS256', 'ES256')),
  ADD COLUMN key_valid_from TIMESTAMPTZ NOT NULL DEFAULT now(),
  ADD COLUMN key_valid_to   TIMESTAMPTZ;
