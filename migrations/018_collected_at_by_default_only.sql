-- adce_app may not supply collected_at on INSERT (DECISIONS.md D1, amended
-- 2026-11-01; SIGNING.md section 6a item 8).
--
-- Migration 015 bounded collected_at to a finite range, but a value inside
-- the range is still the application's choice: a row inserted with a
-- collected_at in the future stays inside its data life for as long as the
-- application likes. A trigger comparing it with clock_timestamp() would
-- bound that and still leave the application choosing a value. Revoking the
-- column removes the surface instead: the column default always applies, so
-- collected_at is the time of the inserting transaction. The same
-- declarative device as migration 009's frozen UPDATE columns, checked by
-- invariant check 12.
--
-- Rows with an earlier collected_at are written by the seed, as superuser.
-- A production loader importing historical data would need a role of its
-- own, with INSERT on collected_at and a bounded check on the value; none
-- exists, and adce_app must not become it.

REVOKE INSERT ON app.customer, app.account, app.txn, app.loan_application FROM adce_app;

GRANT INSERT (customer_id, principal_id, full_name, phone, artefact_id, lineage_id)
  ON app.customer TO adce_app;
GRANT INSERT (account_id, customer_id, account_type, opened_on, artefact_id, lineage_id)
  ON app.account TO adce_app;
GRANT INSERT (txn_id, account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)
  ON app.txn TO adce_app;
GRANT INSERT (application_id, customer_id, amount_requested, status, artefact_id, lineage_id)
  ON app.loan_application TO adce_app;
