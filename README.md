# ADCE: Artefact-Driven Consent Enforcement

Compiling signed consent artefacts into verified database policies.

A DBMS Experiential Learning project. Consent to process personal data is enforced inside PostgreSQL, driven directly by signed consent artefacts, rather than by checks written into each application.

## Run it

The whole demonstration (databases, API, demonstration page and pgAdmin) in containers. You need only Git and Docker: no Python, no make, no settings file to edit.

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) (on Linux, Docker Engine with Compose v2) and start it.
2. Get the code: `git clone https://github.com/nullpointerx0/ADCE.git`
3. In the `ADCE` folder, double-click **`start.bat`** (Windows), or run **`./start.sh`** (Linux, macOS).

The first start downloads and builds images and takes several minutes. The first start needs an internet connection. Later starts work without one: if the build cannot reach the internet, the script warns that the images may be out of date and starts the ones already on the machine. It writes a private `.env` with random passwords, creates keys and data, and opens the page.

- Demonstration page: <http://127.0.0.1:8765/>
- pgAdmin: <http://127.0.0.1:5050/>. Sign in as `admin@example.com` with `PGADMIN_DEFAULT_PASSWORD` from `.env`. The two ADCE servers then connect without asking for a database password.

**Stop:** `stop.bat` or `./stop.sh`. Data and keys are kept. **Update:** `git pull`, then start again. Keep `.env`: the data can only be opened with it.

If another program already uses a port, the start script names the port and the `.env` setting that changes it. Everything listens on this machine only, and the demonstration has no authentication of its own. More: [docs/CONTAINERS.md](docs/CONTAINERS.md).

## What this repository is right now

Status as of 2026-11-22. Evidence is under `docs/evidence/`; `docs/OVERVIEW.md` section 13 has the milestone detail.

**Submission tag: `v2.0.2`.** `v2.0.1`, `v2.0-final` (the demonstration page after the overhaul), `v2.0-pre-ui` and `v1.0-final` stay as fallbacks. Since `v2.0.1`: the Scale chart on the demonstration page no longer joins different queries with lines (a line joins only the same query on the two data sizes), labels every point beside it with its ratio and the two recorded medians in milliseconds (or says the times are not recorded), and has a table under it, query by seed, with rows read, median without, median with and ratio, from the same recorded evidence (`docs/evidence/2026-11-22_scale_chart/`). Since `v2.0-final`: every published compose port (PostgreSQL, both MongoDB instances, the API) binds `127.0.0.1` only, where before they were reachable from the LAN with the development passwords; an optional pgAdmin for browsing the database, off by default (`make pgadmin`, see "Browsing the database with pgAdmin"); and `make down`, `make reset` and the first step of `make demo` stop every compose profile and fail if anything is left. Checks of the combined change: `docs/evidence/2026-11-22_merged_compose/`.

| Item | Status |
|---|---|
| Forced RLS on four governed tables, 28 policies (four of them the auditor's, F5) rendered from one definition (`src/adce/compiler/semantics.py`) | **Built** |
| Faithfulness verifier (M6): every installed policy proved against the specification with Z3 before commit; 20 of 20 implemented mutations detected, M11 (F1) and M15 (F5) included (`make verify`) | **Built** (Phase 2; M11 added with F1) |
| Signed ingestion over HTTP, raw evidence in MongoDB, projection as `adce_ingest`, seed through ingestion; signed format frozen (M2) | **Built** (Phase 3) |
| Withdrawal, erasure worker (peppered, children first), expiry and data-life sweep on pg_cron (M4) | **Built** (Phase 3) |
| Audit hash chain (M5): written by a trigger from the first event; verified by `POST /v1/audit/verify`, `GET /v1/audit/head` and `make verify`; group E attacks | **Built**, with signed anchors in a separate, authenticated MongoDB (`docs/evidence/2026-11-21_t2c/`, `docs/evidence/2026-11-21_anchor/`). The chain detects an edited or deleted entry at that entry. By itself it does not detect a full rewrite from an edit onward, or a cut tail. The signed anchors (`adce.audit.anchor`) detect both up to the last anchor. What anchoring leaves open: entries added after the last anchor (the gap is whatever accrued since it, bounded by the timer interval only while the timer runs; withdrawals are anchored before they respond), and an attacker who controls the database, the anchor store (its admin credential included) and the signing key. On this one-machine setup all three share a host. Over HTTP: live in the running container since the image was rebuilt from a local wheelhouse on 2026-11-21 (`make wheelhouse api-image-offline`; the plain build had failed twice because pip in the build could not reach PyPI); `make smoke-http` passed 9 of 9 against it (`docs/evidence/2026-11-21_api_image/`). The audit routes work over HTTP only in an image built after they were added |
| Benchmark harness: E2 withdrawal path, E3 read overhead (M7) | **Built, preliminary results** (S4): one machine, one client, idle load; E2 under load is a separate row below |
| Demonstration page (`make demo-ui`): the same SQL under two purposes on first load, then four stories (withdrawal lifecycle, proving it is correct, integrity, scale), evidence and a collapsed reference; a live state strip, a data browser and a SQL box; one real HTTP smoke test | **Built** (S5, regrouped in Part C): `make demo-ui`, `make smoke-http` |
| Large demonstration seed: the default seed unchanged plus 5,000 principals, 274,017 transactions, through signed ingestion; a Scale panel | **Built**: `make seed-large`, `docs/evidence/2026-11-21_seed_large/` |
| E1 correctness matrix: eight read attacks by three roles by five artefact states, generated from the test run | **Built**: 120 of 120 cells, `docs/evidence/2026-11-21_e1/` (`make e1`) |
| E3 arm 3 (no supporting indexes); E4 storage overhead at two data sizes; E5 verifier repetitions (N = 10) | **Measured, preliminary**: `docs/evidence/2026-11-21_t2d/` |
| E2 under load: idle, moderate and saturated, at 6, 30 and 120 withdrawals per minute (N = 6 to 120) | **Measured, preliminary**: `docs/evidence/2026-11-21_e2_load/`; L1 and L3a did not move with load or rate |
| FIXES item 8, the compile queue (M2) | **CUT** (unless time remains at the very end). Reason: policies are compiled and proved when `make migrate` installs them, so no worker exists that would claim a queued task |
| E3 arm 4, per-artefact specialisation (M7) | **CUT** (unless time remains at the very end). Reason: it compares an alternative design, and what the project claims does not depend on it |
| The E5 complexity sweep (M7) | **CUT** (unless time remains at the very end). Reason: it bounds how elaborate a policy the verifier can handle; the E5 repetitions and the mutation table are measured and carry the claim |
| F1, bounded staleness (v2): a session older than its declared bound reads no governed rows, and a fence worker outside the data path ends `adce_app` sessions whose snapshot predates a withdrawal | **Built**, tested F1.1 to F1.8, mutation M11 detected, measured: `docs/evidence/2026-11-21_f1/` (branch `v2/f1-staleness`, tag `v2.0-f1`) |
| F2, constraint channel sealing (v2): the primary keys out of the application role's reach, an RLS-aware reference check beside each foreign key, an analyser and planner, normalised constraint errors, invariant checks 9 and 10 | **Built**, tested F2.1 to F2.8, measured: `docs/evidence/2026-11-21_f2/` (branch `v2/f2-sealing`, tag `v2.0-f2`). Residual: deleting a parent still leaks one bit per attempt |
| F5, authorisation time travel (v2): a history of artefact state, a read-only auditor whose policy is the enforcement predicate at an instant it declares, a replay endpoint, mutation M15 | **Built**, tested F5.1 to F5.8, proved, measured: `docs/evidence/2026-11-21_f5/` (branch `v2/f5-time-travel`, tag `v2.0-f5`). The database does not log `adce_app` setting `app.as_of`: the setting is inert for it |
| F3, per-lineage crypto-shredding (v2): a designated column encrypted under a key held in a key store outside PostgreSQL, destroyed at withdrawal | **Built**, tested F3.1 to F3.6, measured: `docs/evidence/2026-11-21_f3/` (branch `v2/f3-crypto-shredding`, tag `v2.0-f3`). A backup of the key store defeats it; the technique is Scope et al.'s (DEXA 2021) |
| F4, multi-Consent-Manager reconciliation (v2) | **CUT** (decided at gate G2, 2026-11-21, unless reopened as stated under Limitations). Reason: it generalises the enforcement key from one lineage to every artefact of the principal, which rewrites all policies and the F5 auditor predicate, adds `principal_id` to every governed row, changes erasure semantics under rule R3 (withdrawing one artefact no longer erases rows another still covers), and breaks existing multi-lineage tests, with a high risk to the verifier proof and to the Tier 1 and 2 suites near the freeze |

First measurements (`docs/evidence/2026-11-21_s4/`, preliminary; median with min and max): a withdrawal excludes the rows from the next new query in 0.0051 s (0.0013 to 0.0082, N = 39), and the erasure worker deletes them 0.0297 s (0.0264 to 0.0498) after the withdrawal commits. **Erased means no transaction starting after the deletion can see the rows; an older open transaction still can**, and did in 39 of 39 runs. Read overhead grows with the rows a query reads: 1.00x for a one-row lookup, **13.70x** for an aggregate over the whole transaction table, because every row read pays one consent lookup; on the large seed (274,017 transactions) that aggregate costs **43.36x** (`docs/evidence/2026-11-21_e3_large/`).

## Read in this order

| File | What it answers |
|---|---|
| `docs/OVERVIEW.md` | The whole project in one place: what it is, how enforcement works, what is built and what is not, limitations |
| `CLAUDE.md` | Working agreement for the agent: stack, conventions, invariants that must never be broken |
| `docs/PRD.md` | What the system does, who it is for, scope, non-goals, success criteria |
| `docs/ARCHITECTURE.md` | Components, how they fit, request flows, failure modes, and which components are built |
| `docs/DATA_MODEL.md` | Full PostgreSQL DDL, MongoDB collections, indexing rationale |
| `docs/DECISIONS.md` | The settled design decisions D1 to D8 and the gate decisions of 2026-11-20 |
| `docs/SIGNING.md` | The signed document format, canonicalisation, verification order and test vectors |
| `docs/API.md` | REST endpoints, request and response shapes, error codes |
| `docs/POLICY_COMPILER.md` | How artefacts become RLS policies, and how faithfulness is to be proven |
| `docs/TESTING.md`, `docs/TESTING_V2.md` | Adversarial correctness suite, invariant checks, what counts as a failure |
| `docs/EVALUATION.md`, `docs/EVALUATION_V2.md` | Experiments, what is measured, how results are reported |
| `docs/FIXES.md` | The ordered corrections applied to the first version |
| `docs/FEATURES_V2.md` | The five v2 features as specified. Built, with the deviations recorded in `docs/DECISIONS.md` D9 to D12: F1, F2, F3, F5. F4 is cut |
| `docs/ROADMAP.md`, `docs/ROADMAP_V2.md` | Milestones and their status |

## Development setup

For working on the code, with Python on the host. Not needed to run the demonstration (see "Run it" above).

**`.env.example` is not for the container demonstration.** It holds development passwords and does not set `COMPOSE_FILE`; `start.bat` and `start.sh` stop if they find such a `.env`, and they write their own when there is none. If you want both, use two clones in folders with different names (the folder name names the volumes), and do not run them at once on the same ports.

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

**If pip inside the API image build cannot reach PyPI** (`docker compose build api` fails with "Could not find a version that satisfies the requirement"): `make wheelhouse` downloads the image's Linux wheels on the host into `wheelhouse/` (git-ignored), and `make api-image-offline` builds the image from them with `--no-index`; then `docker compose up -d --no-build api`. It installs the same pinned dependencies as the plain build (`docker/api/Dockerfile.wheelhouse`). `make up` itself still builds from the plain Dockerfile.

The PostgreSQL bootstrap (role `adce_owner`, `pg_cron`, `pgcrypto`) runs only on an empty data volume. After changing it, run `make reset` before `make up`.

**If you ran `make migrate` on a checkout from commit `d414ec9` to `afb2bf7`:** migration 007 was edited once after being pushed, on 2026-11-01 (the single documented exception, see `CLAUDE.md`). Your next `make migrate` stops with

```
migration refused: applied migration 007_lineage_key.sql has been edited
```

Run `make reset`, then `make up`, `make migrate` and `make seed`. This discards local data, which is all synthetic.

### Browsing the database with pgAdmin

The container demonstration (`start.bat`, `start.sh`) starts it for you. In the development setup it is an optional tool, off by default: `make up`, `make demo` and `make demo-ui` never pull or start it (it sits in the compose profile `tools`).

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

### Database roles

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

## Limitations

The full list is `docs/OVERVIEW.md` section 16. The ones that most affect what the results mean:

- A superuser bypasses row-level security; the application never connects as one.
- **Scaling.** One mitigation was tried and changed nothing (S1: a per-statement clock left the plan and the cost unchanged and failed the verifier; `docs/evidence/2026-11-21_s1/`); others are future work. The policy runs one consent lookup for every row a query reads, so the cost of a query that reads many rows grows with the rows read: 13.70x on the small seed and 43.36x on the large seed for an aggregate over every transaction. Ways to reduce that cost are future work; none is built or measured.
- A transaction opened before a withdrawal can keep reading the rows for as long as its declared bound (`app.max_stale_seconds`, 5 s when unset), even after erasure (F1). A session can raise its own bound; the fence worker, which ends such sessions, helps only while it runs, and its default action, cancel, does not end a session idle in a transaction. A long analytic transaction, READ COMMITTED included, stops returning governed rows once it is older than its bound.
- **What F4 would require (future work, not built).** The enforcement key moves from `lineage_id` to the set of artefacts applicable to a row (issued for its principal, covering its category), so every governed table gains `principal_id` (backfilled, indexed, frozen like the other tags). The read, create and erasable predicates, and the F5 auditor's as-of predicate, become an existential paired with a negated existential (purpose union R1, retention minimum R2 as a `NOT EXISTS`), so the specification, the encoder and the mutations (M12 to M14) change with them, and solver time and `UNKNOWN` counts have to be reported. Erasure changes meaning: under R3 a withdrawal removes one artefact from the applicable set and nothing more, so the erasure worker and the sweep erase a row only when no applicable artefact covers it, which breaks the two-lineage graph test and others that assume one lineage decides. A conflict ledger (`consent.resolution_conflict`) records where two artefacts disagreed. It would be reopened only if F3 is fully integrated, the freeze is more than a day away and every suite and the verifier are green, and only after asking.
- **Crypto-shredding.** What it does not do: a copy of the key store taken before a withdrawal still decrypts (the guarantee is about destruction onward, not retroactive); the deployment key (KEK) is in the application process, and a KMS or HSM, the production answer, is not built; losing the KEK makes every designated column unreadable; decryption is in the application, not in a SQL function, so the database cannot be asked to decrypt; the designated column cannot be filtered or indexed; only a withdrawal destroys a key (expiry and the data-life sweep delete rows, not keys); and the seed does not populate the column.
- **Time travel.** What it does not do: the history starts at migration 030 (an artefact that had already left ACTIVE has no earlier version, so an earlier instant is refused); `sys_from` is the trigger's clock just before commit, so an instant within that sliver of a change can show the new state early, and instants are whole epoch seconds; rows that have been erased cannot be judged; setting `app.as_of` as `adce_app` is not logged (PostgreSQL has no hook on SET), it is inert, and only a replay request made as another role is recorded; a recorded query shape is not what is replayed, because nothing writes `consent.processing_log`; the proof covers the auditor's predicate against its specification, not the history, which the triggers' tests cover.
- **Clock steps.** If the database's clock steps back just after an artefact changed, the next change to it, a withdrawal included, is refused with `409 CONSTRAINT_REFUSED`, and the consent stays active. Send the withdrawal again after a moment. Rare, seen with Docker Desktop on Windows, and not fixed; cause and counts in `docs/OVERVIEW.md` section 16, item 8e.
- **Constraint channels.** PostgreSQL does not apply row security to unique and foreign-key checks. F2 closed the ones this schema had (a primary key a session could supply, a foreign key to a hidden parent); deleting a parent still says whether it has children the session cannot read, one bit per attempt, and no rate limit is built. Native PostgreSQL errors still reach a client that sends SQL on its own connection; timing is out of scope.
- **The audit chain.** The chain detects an edited or deleted entry at that entry. By itself it does not detect a full rewrite from an edit onward, or a cut tail. The signed anchors (`adce.audit.anchor`) detect both up to the last anchor. What anchoring leaves open: entries added after the last anchor (the gap is whatever accrued since it, bounded by the timer interval only while the timer runs; withdrawals are anchored before they respond), and an attacker who controls the database, the anchor store (its admin credential included) and the signing key. On this one-machine setup all three share a host.
- Aggregates over a whole governed table cost 13.70x the unenforced query on the default seed (9,443 transactions) and 43.36x on the large seed (274,017); a three-table join 4.22x and 20.03x; a one-row lookup 1.00x and 1.12x. The cause: every row read pays one consent lookup, so the cost grows with the data.
- The erasure role does not vacuum dead tuples, deliberately, and that time is not measured. Backups, replicas and the write-ahead log are not erased.
- Every measurement is preliminary: one machine and one run per setting. E2 was measured twice with different harnesses (an idle run, N = 39, and a load run with up to 8 reader clients, N = 6 to 120 per cell; they time different things and are not comparable, see the next heading); E3 at two data sizes by one client at idle load. The cache comparison is simulated.

### Two E2 tables, two different measures

The idle run (`docs/evidence/2026-11-21_s4/`, N = 39: L1 median 0.0051 s, L3a median 0.0297 s) and the load run (`docs/evidence/2026-11-21_e2_load/`, N = 6 to 120 per cell: L1 medians 0.0174 to 0.0234 s, L3a medians 0.0484 to 0.0669 s) are not the same measure and their numbers must not be compared. The load run's rows labelled "idle" have 0 reader clients and use the load run's harness; they are not the idle run. The idle run's poller already holds a connection, so its L1 has no connection setup, and its erasure worker starts straight after the response. The load run reads on a new connection, so its L1 includes setup, and it starts the worker only after that first zero-row read, so its L3a includes L1. Even so, part of the L3a gap is not explained. The side-by-side table is in `docs/evidence/2026-11-21_e2_load/README.md` and on the demo page's results section.

## The claim this project makes

Prior work enforces consent inside databases and measures what it costs to read data through such checks. ADCE adds two things: policies generated from signed artefacts with machine-checked faithfulness (built), and measurement of the withdrawal path, meaning how long from a withdrawal arriving to queries no longer returning the data and to physical erasure (measured in a preliminary run, without load).

See `docs/PRD.md` section 2 for the prior work this builds on. Do not claim novelty beyond what is stated there.
