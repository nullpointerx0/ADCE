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
