-- Privilege split, DATA_MODEL.md section 9.

REVOKE ALL ON ALL TABLES IN SCHEMA consent, app FROM PUBLIC;

GRANT USAGE ON SCHEMA consent, app TO adce_app;
GRANT SELECT ON ALL TABLES IN SCHEMA consent TO adce_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.customer, app.account, app.txn,
      app.loan_application TO adce_app;
GRANT INSERT ON consent.consent_event TO adce_app;   -- insert only, never update or delete
