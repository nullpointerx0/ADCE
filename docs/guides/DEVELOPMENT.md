# Development setup

For working on the code, with Python on the host. Not needed to run the demonstration (see the [README](../../README.md)).

**`.env.example` is not for the container demonstration.** It holds development passwords and does not set `COMPOSE_FILE`; `scripts\start.bat` and `scripts/start.sh` stop if they find such a `.env`, and they write their own when there is none. If you want both, use two clones in folders with different names (the folder name names the volumes), and do not run them at once on the same ports.

Needs Docker, GNU make and Python 3.11 or later.

```
cp .env.example .env
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
make install
make keys           # Consent Manager keys and the audit anchor signing key; a clone that already has Consent Manager keys runs `make anchor-keys`
make up
make migrate
make seed
make test
make demo-ui      # the demonstration page, http://127.0.0.1:8765
```

**The demonstration page and other database tools.** The page (`make demo-ui`, 127.0.0.1 only) shows a live state strip, a data browser and an "Ask it yourself" SQL box that runs as `adce_demo` (a member of `adce_app` that cannot switch role; migration 033), one statement at a time, rolled back unless you choose Apply for real. External tools such as pgAdmin, Adminer, DBeaver or `psql` can be pointed at the same database locally (host `localhost`, port 5432 unless `ADCE_POSTGRES_PORT` changes it, database `adce`); the compose file includes an opt-in pgAdmin (below). Connect as `adce_app` and declare a purpose with `SET LOCAL app.purpose = '...'` inside a transaction to see what an application sees; a superuser connection (`postgres`) bypasses row-level security and sees every row, and so does any tool connected as one. Reset the demonstration data with `make seed`, or with Reset demo data on the page, which runs the same command.

**Large demonstration seed (optional).** `make seed-large` replaces the data with the default seed plus about 5,000 more principals (274,017 transactions). It took 5 min 55 s on this machine and the database grew to about 106 MB; allow a few hundred MB of free disk for the volume and WAL. `make seed` puts the default seed back (13 s). `make test` and CI use only the default seed; `make test-large` checks the large one.

**If pip inside the API image build cannot reach PyPI** (`docker compose build api` fails with "Could not find a version that satisfies the requirement"): `make wheelhouse` downloads the image's Linux wheels on the host into `wheelhouse/` (git-ignored), and `make api-image-offline` builds the image from them with `--no-index`; then `docker compose up -d --no-build api`. It installs the same pinned dependencies as the plain build (`docker/Dockerfile.wheelhouse`). `make up` itself still builds from the plain Dockerfile.

The PostgreSQL bootstrap (role `adce_owner`, `pg_cron`, `pgcrypto`) runs only on an empty data volume. After changing it, run `make reset` before `make up`.

## Browsing the database with pgAdmin

The container demonstration (`scripts\start.bat`, `scripts/start.sh`) starts it for you. In the development setup it is an optional tool, off by default: `make up`, `make demo` and `make demo-ui` never pull or start it (it sits in the compose profile `tools`).

1. Choose a login. Copy the two `PGADMIN_` lines of `.env.example` into your own `.env` (git-ignored) and set your own email and password. There is no default password; `make pgadmin` refuses to start with an empty one or with the placeholder.
2. `make pgadmin` starts it (the image is `dpage/pgadmin4:9.19.0`, pulled the first time). Open **http://127.0.0.1:5050** and log in with that email and password. It listens on the loopback address only; nothing publishes it on a LAN address, and it is reachable through a tunnel only if you point the tunnel at port 5050.
3. Under the group **ADCE** are two servers, both on the compose `postgres` service. Neither asks for a database password: at every start the pgAdmin container writes a password file (mode 0600) from `POSTGRES_PASSWORD`, whose development default is in `docker-compose.yml`, into its settings volume. No password is in git or in an image. It follows that the pgAdmin login alone gives a superuser session, and that this login can download the file from pgAdmin's storage manager:
   - **ADCE as superuser (row security does NOT apply)**: the `postgres` login. Every row of every table is visible. Row-level security does not apply to a superuser, so what you see here is not what an application sees.
   - **ADCE as adce_app via SET ROLE (row security applies by convention; RESET ROLE escapes it)**: also the `postgres` login, with pgAdmin set to switch to `adce_app` on connect. This is a superuser session that has switched role. Row security applies to it while the switch holds, and `RESET ROLE` restores superuser and every row. It is a local inspection tool, not part of the enforcement claim. `adce_app` cannot log in to pgAdmin directly: pgAdmin calls `set_config` when it connects, and `adce_app` deliberately cannot (`docs/DECISIONS.md`, invariant A5b).

To see row security in the Query Tool of the second server, run these three lines together (Execute script):

```sql
BEGIN;
SET LOCAL app.purpose = 'LOAN_ASSESSMENT';
SELECT count(*) FROM app.txn;     -- rows the purpose may see (4,020 on the default seed)
```

then `ROLLBACK;` to end the transaction (a transaction older than the staleness bound, 5 seconds by default, reads no governed rows). Now run `SELECT count(*) FROM app.txn;` on its own, without the `SET`: it returns 0, because no purpose is declared. On the first server the same count is 9,443 on the default seed and does not depend on any purpose.

pgAdmin reads the email and password only when it first creates its settings volume; if you change them in `.env` later, run `make pgadmin-reset` first, or the old login stays.

`make pgadmin-down` stops it and keeps its settings (the saved login and preferences) in a volume. `make pgadmin-reset` stops it and deletes that volume. `make down`, `make reset` and the first step of `make demo` stop pgAdmin too, and the last two delete the volume.

The host ports of PostgreSQL, the two MongoDB stores, the API and pgAdmin can be changed with `ADCE_POSTGRES_PORT`, `ADCE_MONGO_PORT`, `ADCE_ANCHOR_PORT`, `ADCE_API_PORT` and `ADCE_PGADMIN_PORT` in `.env` (see `.env.example`). The `make` targets follow them; a bare `pytest` or `python -m adce...` needs the matching `PG_*_DSN`, `MONGO_URI` and `ANCHOR_PORT` in the environment.

## Database roles

| Role | Superuser | Used for |
|---|---|---|
| `postgres` | yes | container bootstrap, the seed loader, and the superuser cases in the adversarial suite |
| `adce_owner` | no | owns the schemas and runs migrations; bound by forced RLS like any other role |
| `adce_app` | no | the only role applications connect as; owns nothing |
| `adce_lifecycle` | no | erases governed rows no purpose can read, and runs the sweep on pg_cron (M4); can read only the key, `lineage_id` and `collected_at` of a governed row, only the consent state its predicate needs, and of principals only `principal_id` and `cm_handle`, to pseudonymise the handle; cannot run VACUUM, deliberately; owns nothing |
| `adce_ingest` | no | ingestion: reads the signing registry, inserts principals, artefacts and audit events, updates only artefact status; no access to schema `app` |

`adce_owner` is deliberately not the image's `POSTGRES_USER`, because that role is a superuser and superusers bypass row-level security even when it is forced.

`make migrate` sets the passwords of `adce_app`, `adce_lifecycle` and `adce_ingest` from `APP_PASSWORD`, `LIFECYCLE_PASSWORD` and `INGEST_PASSWORD` (see `.env.example`). The erasure worker reads its pepper from `ERASURE_PEPPER`; it is never stored in the database.

**`set_config` is revoked from runtime roles.** The bootstrap revokes EXECUTE on `pg_catalog.set_config` from PUBLIC and grants it to `adce_owner` only, so a purpose can change only between statements (TESTING.md A5b). A data volume created before that makes migration 011 stop with `set_config is executable by a runtime role`; run `make reset`. Applications declare purposes with `SET LOCAL app.purpose = '<CODE>'`, which `adce.db.session` does for you.

**pg_cron requirement.** The lifecycle jobs (M4) run under pg_cron as `adce_lifecycle`, which needs `USAGE` on schema `cron`. That schema belongs to the bootstrap superuser, so the bootstrap grants it to `adce_owner` `WITH GRANT OPTION` and migration 010 passes it on. A data volume created before that bootstrap change makes migration 010 stop with `adce_owner cannot grant USAGE on schema cron`; run `make reset`, then `make up`, `make migrate` and `make seed`.
