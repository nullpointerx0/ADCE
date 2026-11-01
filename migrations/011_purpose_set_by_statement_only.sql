-- The session purpose can change only between statements (TESTING.md A5b).
--
-- set_config is the function that changes a setting from inside a statement.
-- Called in a WHERE clause that reads no column of the row, it runs before
-- each row's policy check and can alternate app.purpose row by row, so one
-- statement reads or writes under two purposes. The container bootstrap
-- revokes EXECUTE on it from PUBLIC (it lives in pg_catalog, which only a
-- superuser can change) and grants it back to adce_owner alone, because
-- pg_dump output calls it. Purposes are declared with SET LOCAL, which is a
-- statement and cannot run inside another one.
--
-- This migration changes nothing; it refuses to proceed on a database where
-- the bootstrap's revoke is missing, such as a data volume created before it.
DO $$
BEGIN
  IF has_function_privilege('adce_app', 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE')
     OR has_function_privilege('adce_lifecycle', 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE') THEN
    RAISE EXCEPTION 'set_config is executable by a runtime role in %', current_database()
      USING HINT = 'the bootstrap revokes it on a new volume: run make reset, then make up';
  END IF;
  IF NOT has_function_privilege('adce_owner', 'pg_catalog.set_config(text, text, boolean)', 'EXECUTE') THEN
    RAISE EXCEPTION 'adce_owner cannot execute set_config in %, so it cannot restore a dump', current_database()
      USING HINT = 'the bootstrap grants it on a new volume: run make reset, then make up';
  END IF;
END
$$;
