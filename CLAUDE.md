# Working agreement

Read `docs/PRD.md` and `docs/ARCHITECTURE.md` before writing code. Read `docs/DATA_MODEL.md` before touching the schema.

## Stack

- PostgreSQL 16 or later. Row-level security is the enforcement mechanism, not an optional extra.
- MongoDB 7 for raw artefact documents only.
- Python 3.11 or later. psycopg 3 for PostgreSQL, pymongo for MongoDB, FastAPI for HTTP, pytest for tests.
- z3-solver for policy verification.
- Docker Compose for local services. No cloud dependencies.

## Repository layout

```
adce/
  docs/                  specifications, already written
  migrations/            numbered SQL files, forward only
  src/adce/
    ingest/              artefact receipt, signature verification, projection
    compiler/            artefact to policy compilation
    verifier/            Z3 faithfulness checking
    lifecycle/           withdrawal, expiry, erasure
    audit/               hash chain writing and verification
    api/                 FastAPI app
    db/                  connection handling, session purpose management
  tests/
    unit/
    adversarial/         bypass attempts, see docs/TESTING.md
    integration/
  bench/                 workload generator and measurement harness
  seed/                  synthetic data generation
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
make up          docker compose up -d
make migrate     apply migrations in order
make seed        generate synthetic principals, artefacts and governed data
make test        unit + adversarial + integration
make bench       run the evaluation workloads in docs/EVALUATION.md
make verify      run audit chain verification and policy faithfulness checks
```

## What not to do

- Do not add consent checks in application code. The point of the project is that the database enforces it. Application-side checks hide enforcement bugs.
- Do not cache policy decisions. Withdrawal must take effect on the next query, and caching is what makes that fail.
- Do not store enforcement state in MongoDB. MongoDB holds evidence only.
- Do not invent performance numbers in documentation or comments. Measurements come from `make bench` only.
- Do not claim legal compliance anywhere in code, comments, or documentation. Say what the system enforces, not what the law requires of a deployment.
