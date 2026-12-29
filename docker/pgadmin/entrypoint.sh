#!/usr/bin/env bash
# Writes a PostgreSQL password file for the two servers in servers.json from POSTGRES_PASSWORD, then runs the pgAdmin
# image's own entrypoint. It runs at every start, so an existing settings volume gets the file too.
#
# In server mode pgAdmin reads a PassFile only from inside the signed-in user's storage directory, so "/.pgpass" in
# servers.json means <storage>/<login>/.pgpass, where <login> is the email as pgAdmin turns it into a directory name.
# The password is never printed. It ends up in the pgadmindata volume, readable by pgAdmin and by the pgAdmin login.
set -euo pipefail

email="${PGADMIN_DEFAULT_EMAIL:-}"
password="${POSTGRES_PASSWORD:-}"
unset POSTGRES_PASSWORD

if [[ -n $email && -n $password ]]; then
    name=$email
    if [[ $name == [0-9]* ]]; then name="pga_user_$name"; fi
    name=${name//@/_}
    name=${name//\//slash}
    name=${name//\\/slash}
    directory="/var/lib/pgadmin/storage/$name"
    # In a password file, "\" and ":" inside a field are escaped with "\".
    password=${password//\\/\\\\}
    password=${password//:/\\:}
    (
        umask 077
        mkdir -p "$directory"
        printf 'postgres:5432:*:postgres:%s\n' "$password" >"$directory/.pgpass.new"
        mv -f "$directory/.pgpass.new" "$directory/.pgpass"
    )
fi
unset password

exec /entrypoint.sh "$@"
