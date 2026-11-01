-- The data category of each governed table (DECISIONS.md D2, FIXES.md item 5).
--
-- The policy installer (src/adce/compiler/install.py) reads this table and
-- renders condition 6 with each table's category as a literal; it refuses to
-- install at all if a governed table has no row here. The category of a table
-- is static, so it is resolved when the policy is compiled; whether an
-- artefact covers it is not, so that is a runtime lookup in
-- consent.artefact_category, served by its primary key.
--
-- The four category codes were seed data until now. The mapping references
-- them, so they move here, and the seed no longer writes or truncates them.

INSERT INTO consent.data_category (category_code, description) VALUES
  ('CONTACT_DETAILS',   'Name and phone number'),
  ('ACCOUNT_DETAILS',   'Account type and opening date'),
  ('BANK_TRANSACTIONS', 'Transaction history'),
  ('LOAN_DETAILS',      'Loan application details')
ON CONFLICT (category_code) DO NOTHING;

CREATE TABLE consent.table_category (
  schema_name   text NOT NULL,
  table_name    text NOT NULL,
  category_code text NOT NULL REFERENCES consent.data_category (category_code),
  PRIMARY KEY (schema_name, table_name)
);

INSERT INTO consent.table_category (schema_name, table_name, category_code) VALUES
  ('app', 'customer',         'CONTACT_DETAILS'),
  ('app', 'account',          'ACCOUNT_DETAILS'),
  ('app', 'txn',              'BANK_TRANSACTIONS'),
  ('app', 'loan_application', 'LOAN_DETAILS');

REVOKE ALL ON consent.table_category FROM PUBLIC;
-- Not read by any policy at run time (the category is a literal in the
-- policy text). adce_lifecycle may read it, per the narrowed grant list
-- (DECISIONS.md D5); adce_app has no need to.
GRANT SELECT ON consent.table_category TO adce_lifecycle;
