-- Gate decision G2-4: rows whose own artefact covers their table's category
-- while their parent row's artefact does not cover the parent's category
-- (an uncovered parent with covered children), in the current seed.
-- "Covers" means the artefact named by the row's evidence tag lists the
-- category of the row's table (consent.table_category).
WITH covered AS (
  SELECT 'customer' AS t, c.customer_id AS k, EXISTS (
           SELECT 1 FROM consent.artefact_category ac WHERE ac.artefact_id = c.artefact_id
             AND ac.category_code = 'CONTACT_DETAILS') AS ok FROM app.customer c
  UNION ALL
  SELECT 'account', a.account_id, EXISTS (
           SELECT 1 FROM consent.artefact_category ac WHERE ac.artefact_id = a.artefact_id
             AND ac.category_code = 'ACCOUNT_DETAILS') FROM app.account a
)
SELECT 'accounts with an uncovered customer' AS children, count(*) FROM app.account a
  JOIN covered p ON p.t = 'customer' AND p.k = a.customer_id
  WHERE NOT p.ok AND EXISTS (SELECT 1 FROM consent.artefact_category ac WHERE ac.artefact_id = a.artefact_id
                               AND ac.category_code = 'ACCOUNT_DETAILS')
UNION ALL
SELECT 'loans with an uncovered customer', count(*) FROM app.loan_application l
  JOIN covered p ON p.t = 'customer' AND p.k = l.customer_id
  WHERE NOT p.ok AND EXISTS (SELECT 1 FROM consent.artefact_category ac WHERE ac.artefact_id = l.artefact_id
                               AND ac.category_code = 'LOAN_DETAILS')
UNION ALL
SELECT 'transactions with an uncovered account', count(*) FROM app.txn x
  JOIN covered p ON p.t = 'account' AND p.k = x.account_id
  WHERE NOT p.ok AND EXISTS (SELECT 1 FROM consent.artefact_category ac WHERE ac.artefact_id = x.artefact_id
                               AND ac.category_code = 'BANK_TRANSACTIONS');
