-- adce_lifecycle loses SELECT on consent.table_category (FIXES.md item 5,
-- correcting migration 016).
--
-- The grant was made because the table was on the narrowed list of what the
-- lifecycle role may read (DECISIONS.md D5). It is not a predicate input:
-- the installer writes each table's category into the policy as a literal,
-- so no policy, and no role evaluating one, reads the table at run time.
-- What the role does not need it does not hold.

REVOKE SELECT ON consent.table_category FROM adce_lifecycle;
