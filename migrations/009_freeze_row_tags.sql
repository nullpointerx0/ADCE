-- adce_app may not change a governed row's artefact_id, lineage_id or
-- collected_at (DECISIONS.md D1, amended 2026-11-01).
--
-- artefact_id and lineage_id: an UPDATE could otherwise move a row's tags to
-- another lineage the session can read, rewriting the evidence of which
-- artefact authorised collection.
-- collected_at: the data-life condition is collected_at + data_life_days > t,
-- so moving collected_at forward would make a row past its retention visible
-- again, and the UPDATE's WITH CHECK would pass because the row is visible
-- under the new value. That defeats data-life expiry (PRD FR4.4).
--
-- Column privileges rather than a predicate: a blanket freeze is declarative,
-- visible in the catalogs, and checked by invariant check 12. Every other
-- column stays updatable, under the UPDATE policy.

REVOKE UPDATE ON app.customer, app.account, app.txn, app.loan_application FROM adce_app;

GRANT UPDATE (customer_id, principal_id, full_name, phone)
  ON app.customer TO adce_app;
GRANT UPDATE (account_id, customer_id, account_type, opened_on)
  ON app.account TO adce_app;
GRANT UPDATE (txn_id, account_id, amount, txn_time, merchant_category)
  ON app.txn TO adce_app;
GRANT UPDATE (application_id, customer_id, amount_requested, status)
  ON app.loan_application TO adce_app;
