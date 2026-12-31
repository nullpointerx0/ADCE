#!/usr/bin/env bash
# Start the whole ADCE demonstration with Docker (Linux and macOS). Safe to run again: it keeps .env and every volume.
# Needs only Docker with Compose v2. Windows: scripts\start.bat. Stop with scripts/stop.sh. Details: docs/guides/CONTAINERS.md.
#
# ADCE_NO_BROWSER=1 does not open the page; ADCE_START_TIMEOUT=seconds changes the wait (default 600).
# Keep this compatible with bash 3.2, which macOS ships.
set -u

cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
TIMEOUT=${ADCE_START_TIMEOUT:-600}

say() { printf '%s\n' "$*"; }
fail() { printf '\n%s\n' "$*" >&2; exit 1; }

# The value compose would use: the shell environment first, then .env, then the default given.
setting() {
    local name=$1 value=""
    if [ -n "${!name+set}" ]; then
        value=${!name}
    elif [ -f .env ]; then
        value=$(sed -n "s/^[[:space:]]*$name[[:space:]]*=//p" .env | tail -n 1 | tr -d '\r' |
            sed -e 's/[[:space:]]#.*$//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")
    fi
    printf '%s' "${value:-${2:-}}"
}

command -v docker >/dev/null 2>&1 ||
    fail "Docker is not installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/), start it, then run this again."
version=$(docker compose version --short 2>/dev/null) ||
    fail "Docker Compose v2 is not available ('docker compose' does not work). Install or update Docker Desktop, then run this again."
major=${version#v}
major=${major%%.*}
case $major in
    '' | *[!0-9]* | 0 | 1) fail "Docker Compose v2 or later is needed; this is '$version'. Update Docker Desktop." ;;
esac
problem=$(docker info 2>&1 >/dev/null) ||
    fail "The Docker engine is not answering. Start Docker Desktop, wait until it says it is running, then run this again.
$(printf '%s\n' "$problem" | tail -n 3)"

if [ ! -f .env ]; then
    project=$(docker compose -f docker-compose.yml config | sed -n 's/^name: //p' | head -n 1)
    [ -n "$project" ] || fail "docker compose could not read docker-compose.yml (see the message above)."
    existing=$(docker volume ls -q | grep -E "^${project}_(pgdata|mongodata|anchordata|cm_keys|anchor_keys|pgadmindata)$" | tr '\n' ' ')
    [ -z "$existing" ] || fail "There is no .env here, but volumes of the project '$project' already exist:
  $existing
A new .env would have new passwords and keys that do not match the data in them, so nothing was changed.
Either put the .env that belongs to these volumes back in this folder, or, only if you do not need their data,
remove them yourself (this deletes the data): docker volume rm $existing
To keep them and run a second, separate copy, clone into a folder with a different name."
    say "No .env yet: creating one with fresh random passwords (the first run downloads and builds images)."
    docker compose -f docker/setup.yml run --rm --build make-env || fail "Creating .env failed (see the messages above). The first start needs an internet connection."
    [ -f .env ] || fail "Creating .env failed: the file is not there."
fi

# An existing .env is read, never changed.
services=$(docker compose --profile tools config --services) ||
    fail "docker compose cannot use this .env (see the message above). Nothing was changed."
printf '%s\n' "$services" | grep -qx init ||
    fail "This .env does not load docker/compose.demo.yml through COMPOSE_FILE, so it is not a container demonstration .env
(a copy of .env.example, used for development with make, looks like this). It was not changed.
If you do not need it, or its volumes, move it away and run this again. If it belongs to a development setup you want
to keep, use a second clone in a folder with a different name for the demonstration. See docs/guides/CONTAINERS.md."
email=$(setting PGADMIN_DEFAULT_EMAIL)
if [ -z "$email" ] || [ -z "$(setting PGADMIN_DEFAULT_PASSWORD)" ]; then
    fail "This .env has no pgAdmin login. Add PGADMIN_DEFAULT_EMAIL and your own PGADMIN_DEFAULT_PASSWORD to it, then run this again."
fi

# Ports. A port this project's own running container already publishes is not a conflict.
busy=""
seen=" "
check_port() { # service, port inside the container, setting name ('' if fixed), default, label
    local port
    if [ -n "$3" ]; then port=$(setting "$3" "$4"); else port=$4; fi
    case $port in
        '' | *[!0-9]*) fail "$3 in .env is '$port', not a port number." ;;
    esac
    case $seen in
        *" $port "*) fail "Port $port is set for two services. Give each ADCE_*_PORT in .env its own number (8765 is taken by the demonstration page)." ;;
    esac
    seen="$seen$port "
    if [ "$(docker compose --profile tools port "$1" "$2" 2>/dev/null)" = "127.0.0.1:$port" ]; then return 0; fi
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
        if [ -n "$3" ]; then
            busy="$busy
  Port $port ($5) is already in use. Stop the program using it, or set $3=<free port> in .env."
        else
            busy="$busy
  Port $port ($5) is already in use. This port is fixed: stop the program or stack using it."
        fi
    fi
}
check_port demo-ui 8765 "" 8765 "demonstration page"
check_port postgres 5432 ADCE_POSTGRES_PORT 5432 "PostgreSQL"
check_port mongo 27017 ADCE_MONGO_PORT 27017 "MongoDB evidence store"
check_port mongo-anchor 27017 ADCE_ANCHOR_PORT 27018 "MongoDB anchor store"
check_port api 8000 ADCE_API_PORT 8000 "API"
check_port pgadmin 80 ADCE_PGADMIN_PORT 5050 "pgAdmin"
[ -z "$busy" ] || fail "Cannot start:$busy
Then run this again."

diagnose() {
    printf '\n%s\n\n' "$1" >&2
    docker compose --profile tools ps -a >&2
    printf '\nLast lines of the init log:\n' >&2
    docker compose --profile tools logs --tail 40 init >&2
    printf '\nOther logs: docker compose logs <service>. Your data and .env were kept.\n' >&2
    exit 1
}

say "Starting the services (the first start takes several minutes)..."
if ! docker compose --profile tools up -d --build; then
    # Building looks up the base images online. Without a connection, images that are already here can still be started.
    images=$(docker compose --profile tools config --images | sort -u)
    [ -n "$images" ] || diagnose "docker compose up failed."
    missing=""
    for image in $images; do
        docker image inspect "$image" >/dev/null 2>&1 || missing="$missing
  $image"
    done
    [ -z "$missing" ] || fail "docker compose up failed (see the messages above), and these images are not on this machine yet:$missing
The first start needs an internet connection to download and build them. Connect, then run this again. Your data and .env were kept."
    printf '\nWARNING: building or starting failed (see the messages above). Every image is already on this machine, so trying
again without building. The images may be out of date: after a git pull, start once with an internet connection.\n\n' >&2
    docker compose --profile tools up -d --no-build || diagnose "docker compose up failed, also without building."
fi

pg_admin_port=$(setting ADCE_PGADMIN_PORT 5050)
api_port=$(setting ADCE_API_PORT 8000)
demo_url="http://127.0.0.1:8765/"
pgadmin_url="http://127.0.0.1:$pg_admin_port/"

# $1: URL from this machine; $2: the same service from inside the compose network, used if there is no curl or wget.
answers() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --noproxy '*' --max-time 5 -o /dev/null "$1" 2>/dev/null
    elif command -v wget >/dev/null 2>&1; then
        wget -q --no-proxy -T 5 -t 1 -O /dev/null "$1" 2>/dev/null
    else
        docker compose exec -T demo-ui python -c "import sys,urllib.request; urllib.request.urlopen(sys.argv[1], timeout=4)" "$2" >/dev/null 2>&1
    fi
}

say "Waiting until the initialisation has finished and the pages answer..."
deadline=$((SECONDS + TIMEOUT))
while :; do
    state=""
    container=$(docker compose ps -a -q init)
    [ -z "$container" ] || state=$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$container")
    case $state in
        "exited 0")
            if answers "http://127.0.0.1:$api_port/v1/health" "http://api:8000/v1/health" &&
                answers "$demo_url" "http://127.0.0.1:8765/" &&
                answers "${pgadmin_url}misc/ping" "http://pgadmin/misc/ping"; then
                break
            fi
            ;;
        "exited "*) diagnose "The initialisation failed ($state)." ;;
    esac
    [ "$SECONDS" -lt "$deadline" ] || diagnose "Not ready after $TIMEOUT seconds (init: ${state:-no container})."
    sleep 3
done

say ""
say "ADCE is running."
say "  Demonstration page : $demo_url"
say "  pgAdmin            : $pgadmin_url"
say "  pgAdmin email      : $email"
say "  pgAdmin password   : PGADMIN_DEFAULT_PASSWORD in $(pwd)/.env"
say "Stop with scripts/stop.sh (keeps the data). Run scripts/start.sh to start again."

if [ -z "${ADCE_NO_BROWSER:-}" ]; then
    case $(uname -s) in
        Darwin) open "$demo_url" >/dev/null 2>&1 || true ;;
        *) if command -v xdg-open >/dev/null 2>&1; then xdg-open "$demo_url" >/dev/null 2>&1 || true; fi ;;
    esac
fi
exit 0
