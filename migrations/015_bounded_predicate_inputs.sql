-- Every column the predicates compute with has a finite, bounded range.
-- Reasoning: docs/SIGNING.md section 6a item 8.
--
-- The predicates run per row. A value that makes the data-life sum leave the
-- timestamptz range raises an error for every read of the table that reaches
-- the row, so one bad row takes out the read path rather than one request.
-- A non-finite time does the opposite: 'infinity' plus any data life is later
-- than every t, so the row never leaves its data life and is never erasable.
--
-- collected_at is bounded by 10000-01-01: the latest time the artefact
-- schema can express, so that bound plus the longest data life (36500 days,
-- migration 014) stays in range, and a time psycopg can still load. Without
-- the bound adce_app could insert a row near the timestamptz maximum while its
-- artefact's data life is short, and a later valid supersession with a long
-- one would make every read of the table fail
-- (tests/adversarial/test_predicate_ranges.py).
--
-- The artefact and key windows are only compared, never added to, but
-- 'infinity' passes consent_expiry > consent_start and means consent that
-- never expires, and psycopg cannot load an infinite time at all.

ALTER TABLE app.customer
  ADD CONSTRAINT customer_collected_at_range
  CHECK (isfinite(collected_at) AND collected_at < '10000-01-01 00:00:00+00');
ALTER TABLE app.account
  ADD CONSTRAINT account_collected_at_range
  CHECK (isfinite(collected_at) AND collected_at < '10000-01-01 00:00:00+00');
ALTER TABLE app.txn
  ADD CONSTRAINT txn_collected_at_range
  CHECK (isfinite(collected_at) AND collected_at < '10000-01-01 00:00:00+00');
ALTER TABLE app.loan_application
  ADD CONSTRAINT loan_application_collected_at_range
  CHECK (isfinite(collected_at) AND collected_at < '10000-01-01 00:00:00+00');

ALTER TABLE consent.consent_artefact
  ADD CONSTRAINT consent_artefact_window_finite
  CHECK (isfinite(consent_start) AND isfinite(consent_expiry));

ALTER TABLE consent.consent_manager
  ADD CONSTRAINT consent_manager_key_window_finite
  CHECK (isfinite(key_valid_from) AND (key_valid_to IS NULL OR isfinite(key_valid_to)));
