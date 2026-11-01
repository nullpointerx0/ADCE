-- data_life_days is at most 36500 (100 years). Reasoning: docs/SIGNING.md section 6a, item 8.
--
-- The data-life condition adds data_life_days, as days, to collected_at.
-- With a large enough value that sum is outside the timestamptz range and
-- raises "timestamp out of range", so one validly signed artefact with an
-- extreme dataLifeDays would make every read of its lineage fail with an
-- error instead of returning rows. The artefact schema refuses it at
-- ingestion; this constraint keeps any other write path from storing it, and
-- it is a proof assumption (semantics.ASSUMPTIONS).

ALTER TABLE consent.consent_artefact
  ADD CONSTRAINT consent_artefact_data_life_days_max CHECK (data_life_days <= 36500);
