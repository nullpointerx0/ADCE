# Working agreement

Read `docs/history/PRD.md` and `docs/design/ARCHITECTURE.md` before writing code. Read `docs/design/DATA_MODEL.md` before touching the schema.

## Stack

- PostgreSQL 16 or later. Row-level security is the enforcement mechanism, not an optional extra.
- MongoDB 7 for raw artefact documents and, in a second instance (`mongo-anchor`, authentication on), the signed audit anchors. Evidence only; never enforcement state.
- Python 3.11 or later. psycopg 3 for PostgreSQL, pymongo for MongoDB, FastAPI for HTTP, pytest for tests, cryptography, jsonschema and rfc8785 (pinned) for signing.
- z3-solver (pinned) for policy verification.
- Docker Compose for local services. No cloud dependencies.

## Repository layout

What exists today.

```
adce/
  docs/                  OVERVIEW, DECISIONS, SIGNING, STATUS, LIMITATIONS; design/, guides/, evaluation/, history/
                         (DECISIONS.md and SIGNING.md stay at the top: applied migrations cite those paths)
  migrations/            numbered SQL files, forward only
  docker/                API and demo image, demo and offline compose files, setup, stack_down.py
    postgres/            PostgreSQL image (pg_cron) and the bootstrap script
    pgadmin/             pgAdmin entrypoint and server list
  src/adce/
    ingest/              signature verification, JSON Schemas, ingestion service, MongoDB evidence store
    lifecycle/           erasure worker (holds the pepper), the expiry and data-life sweep, and the F1 fence worker
    compiler/            semantics.py (the one predicate definition) and the policy installer
    verifier/            parse stored policies, encode them in SMT, prove them against spec.py; mutations
    audit/               audit chain verification and head export; signed anchors in a second MongoDB (M5)
    crypto/              F3: per-lineage keys in a key store outside PostgreSQL, AES-GCM for the designated column
    seal/                F2: the constraint channel analyser and the planner that generates migration 028
    api/                 FastAPI app: health, artefact ingestion, withdrawal, artefact read, F5 replay (asks the auditor role's as-of policy)
    db/                  connection settings, migration runner, session purpose management
    seed/                synthetic data generation and Consent Manager key generation
  tests/
    unit/
    adversarial/         bypass attempts, see docs/evaluation/TESTING.md
    integration/
    vectors/             RFC 8785 vectors and the committed signing vectors
  seed/                  README; keys/ is generated locally by make keys and never committed
  bench/                 E2 and E3 harness (make bench), sim/cache_sim.py (SIMULATED); results/ is git-ignored,
                         evidence/ holds the recorded runs that documents quote
  demo/                  demonstration scripts, live panels (panels/) and the local page (ui/); never edits src, migrations or tests
  scripts/               start and stop the container demonstration (.bat, .sh; docs/guides/CONTAINERS.md)
```

## Invariants that must never be broken

These are correctness requirements, not style preferences. If a change would violate one, stop and flag it instead of proceeding.

1. **Fail closed.** An unset or unknown session purpose yields zero rows. Never treat a missing purpose as permission to read everything.
2. **Force RLS on every governed table.** `ALTER TABLE ... FORCE ROW LEVEL SECURITY`. Without this the table owner silently bypasses enforcement.
3. **The application role is never the table owner and never a superuser.** Migrations run as owner; the application connects as `adce_app`.
4. **Session purpose is set with `SET LOCAL` inside a transaction.** Connection pooling means a purpose that outlives its transaction leaks into the next request.
5. **Verify signatures before anything else.** An artefact that fails verification is never stored in PostgreSQL and never generates a policy.
6. **Audit entries are append only.** No UPDATE or DELETE grants on `consent_event` for any role except the migration owner.
7. **The raw artefact in MongoDB is never modified.** It is evidence. Corrections arrive as new artefacts that supersede old ones.
8. **Erasure is physical.** Setting a status flag is not erasure. Erasure removes rows and is recorded as a separate event.
9. **Every enforcement decision is traceable.** Each PostgreSQL artefact row stores the MongoDB document id it was projected from.

## Conventions

- SQL keywords uppercase, identifiers lowercase with underscores.
- Timestamps are `timestamptz`, stored and compared in UTC.
- Money and quantities are never floats.
- Migrations are forward only and numbered `NNN_description.sql`. Never edit an applied migration.
  - One documented exception, dated 2026-11-01: migration `007_lineage_key.sql` was edited after it was pushed, replacing its refusal of non-empty governed tables with an un-force, backfill, re-force step, so that databases holding rows can migrate. A later migration could not have done this, because 007 runs and refuses before any later migration is reached. The edit is tested on a populated database (`tests/integration/test_migration_007_backfill.py`). Recorded in `docs/DECISIONS.md` D8. There is no second exception.
- Every policy-relevant column is indexed. If you add a predicate to a policy, add the index in the same change.
- Tests accompany the change that needs them. An adversarial test is added whenever a new access path is introduced (new table, view, or function).

## Commands

```
scripts\start.bat / scripts/start.sh   container demonstration with pgAdmin, no Python or make needed; scripts\stop.bat / scripts/stop.sh stop it
                 host ports: ADCE_POSTGRES_PORT, ADCE_MONGO_PORT, ADCE_ANCHOR_PORT, ADCE_API_PORT, ADCE_PGADMIN_PORT in .env
make install     pip install -e ".[dev]"
make keys        generate this clone's Consent Manager key pairs into seed/keys/
make up          docker compose up -d --build --wait
make down        stop every compose profile (python docker/stack_down.py); exits non-zero if anything is left
make reset       the same with -v (drops the PostgreSQL, evidence and anchor volumes, and pgAdmin's settings if they exist)
make pgadmin     opt-in pgAdmin on 127.0.0.1:5050 (compose profile tools; needs PGADMIN_DEFAULT_EMAIL and PGADMIN_DEFAULT_PASSWORD); make pgadmin-down stops it, make pgadmin-reset also deletes its settings volume
make migrate     apply migrations in order, then install the policies
make seed        generate synthetic principals, artefacts and governed data
make test        unit + adversarial + integration
make worker      run the erasure worker once (needs ERASURE_PEPPER in the environment)
make sweep       run the expiry and data-life sweep once; make sweep-schedule puts it on pg_cron
make shred-reconcile  F3: delete the key of every destroyed lineage from the key store (python -m adce.crypto.shred keygen prints an ADCE_KEK)
make seal-check  invariant checks 9 and 10: no open constraint channel (python -m adce.seal.analyser lists every constraint)
make fence       run the F1 fence worker once (FENCE_ACTION=cancel|terminate); make fence-watch loops
make verify      prove the installed policies, run the mutation tests, write bench/evidence/
```

`make bench` writes `bench/results/<timestamp>/` and reloads the seed when it finishes; results quoted in documents are copied to `bench/evidence/`. `make verify` also verifies the audit chain. Demonstration: `make demo-ui`, `make smoke-http` (needs the API container current); `make demo` step 1 deletes the database volumes.

## What not to do

- Do not add consent checks in application code. The point of the project is that the database enforces it. Application-side checks hide enforcement bugs.
- Do not cache policy decisions. Withdrawal must take effect on the next query, and caching is what makes that fail.
- Do not store enforcement state in MongoDB. MongoDB holds evidence only.
- Do not invent performance numbers in documentation or comments. Measurements come from `make bench` only.
- Do not claim legal compliance anywhere in code, comments, or documentation. Say what the system enforces, not what the law requires of a deployment.
