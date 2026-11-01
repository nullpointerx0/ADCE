#!/bin/bash
# Runs once, as the bootstrap superuser, on an empty data directory.
#
# adce_owner is created here rather than by POSTGRES_USER because the image
# makes POSTGRES_USER a superuser, and superusers bypass row-level security
# even when it is forced. The owner must be an ordinary role so that
# FORCE ROW LEVEL SECURITY actually binds it (TESTING.md C1 versus C2).
#
# Extensions that need superuser are created here too. Everything else is
# done by migrations running as adce_owner.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
     -v owner_pw="$ADCE_OWNER_PASSWORD" -v db="$POSTGRES_DB" <<-'EOSQL'
	CREATE ROLE adce_owner LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB CREATEROLE
	  PASSWORD :'owner_pw';
	ALTER DATABASE :"db" OWNER TO adce_owner;
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-'EOSQL'
	CREATE EXTENSION IF NOT EXISTS pg_cron;
	CREATE EXTENSION IF NOT EXISTS pgcrypto;
	-- Lets migrations pass cron USAGE to adce_lifecycle, which runs the
	-- lifecycle jobs (DECISIONS.md D1). adce_owner cannot grant on a schema
	-- the superuser owns without this.
	GRANT USAGE ON SCHEMA cron TO adce_owner WITH GRANT OPTION;
EOSQL

# set_config is the one way to change a setting inside a statement, which
# lets a WHERE clause switch app.purpose row by row (TESTING.md A5b). Only
# adce_owner keeps it, because pg_dump output calls it and the owner must be
# able to restore a dump. Applied to template1 too, so databases created
# later inherit it.
for db in "$POSTGRES_DB" template1; do
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$db" <<-'EOSQL'
	REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC;
	GRANT EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) TO adce_owner;
EOSQL
done
