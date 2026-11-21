# ADCE: Artefact-Driven Consent Enforcement

Compiling signed consent artefacts into verified database policies.

A DBMS Experiential Learning project. Consent to process personal data is enforced inside PostgreSQL, driven directly by signed consent artefacts, rather than by checks written into each application.

## What this repository is right now

Built and tested on `main`: Docker services, 21 forward-only migrations, the role split, forced row-level security on the four governed tables with 24 policies rendered from one definition (`src/adce/compiler/semantics.py`) and installed by `src/adce/compiler/install.py`, the purpose-scoped session helper, signature verification per `docs/SIGNING.md` with 47 committed test vectors, the deterministic seed generator, and the adversarial and invariant test suites.

Built in Phase 2 (2026-11-20): the faithfulness verifier (M6). `make migrate` reads every policy back from `pg_policy`, proves it against the specification with Z3, and installs nothing that does not prove FAITHFUL; 18 implemented mutations of the policies and artefacts are all detected (`make verify`).

Built in Phase 3 (2026-11-21): signed ingestion over HTTP with the raw documents kept in MongoDB (M2), the seed going through that ingestion (FIXES item 12), withdrawal, the erasure worker and the expiry and data-life sweep (M4), and the audit hash chain from the first event. The signed format froze on 2026-11-21.

Designed and not built yet: audit chain verification and the group E attacks (M5), the measurement harness (M7) and the five v2 features. `docs/OVERVIEW.md` is the single reference, and its section 13 says exactly what is built.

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
| `docs/FEATURES_V2.md` | The five v2 features, designed and not built |
| `docs/ROADMAP.md`, `docs/ROADMAP_V2.md` | Milestones and their status |

## Quick start

Needs Docker, GNU make and Python 3.11 or later.

```
cp .env.example .env
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
make install
make keys
make up
make migrate
make seed
make test
```

The PostgreSQL bootstrap (role `adce_owner`, `pg_cron`, `pgcrypto`) runs only on an empty data volume. After changing it, run `make reset` before `make up`.

**If you ran `make migrate` on a checkout from commit `d414ec9` to `afb2bf7`:** migration 007 was edited once after being pushed, on 2026-11-01 (the single documented exception, see `CLAUDE.md`). Your next `make migrate` stops with

```
migration refused: applied migration 007_lineage_key.sql has been edited
```

Run `make reset`, then `make up`, `make migrate` and `make seed`. This discards local data, which is all synthetic.

### Database roles

| Role | Superuser | Used for |
|---|---|---|
| `postgres` | yes | container bootstrap, the seed loader, and the superuser cases in the adversarial suite |
| `adce_owner` | no | owns the schemas and runs migrations; bound by forced RLS like any other role |
| `adce_app` | no | the only role applications connect as; owns nothing |
| `adce_lifecycle` | no | erases governed rows no purpose can read, and runs the pg_cron lifecycle jobs (M4); can read only the key, `lineage_id` and `collected_at` of a governed row, only the consent state its predicate needs, and nothing about principals; owns nothing |

`adce_owner` is deliberately not the image's `POSTGRES_USER`, because that role is a superuser and superusers bypass row-level security even when it is forced.

`make migrate` sets the passwords of `adce_app` and `adce_lifecycle` from `APP_PASSWORD` and `LIFECYCLE_PASSWORD` (see `.env.example`).

**`set_config` is revoked from runtime roles.** The bootstrap revokes EXECUTE on `pg_catalog.set_config` from PUBLIC and grants it to `adce_owner` only, so a purpose can change only between statements (TESTING.md A5b). A data volume created before that makes migration 011 stop with `set_config is executable by a runtime role`; run `make reset`. Applications declare purposes with `SET LOCAL app.purpose = '<CODE>'`, which `adce.db.session` does for you.

**pg_cron requirement.** The lifecycle jobs (M4) run under pg_cron as `adce_lifecycle`, which needs `USAGE` on schema `cron`. That schema belongs to the bootstrap superuser, so the bootstrap grants it to `adce_owner` `WITH GRANT OPTION` and migration 010 passes it on. A data volume created before that bootstrap change makes migration 010 stop with `adce_owner cannot grant USAGE on schema cron`; run `make reset`, then `make up`, `make migrate` and `make seed`.

## The claim this project makes

Prior work enforces consent inside databases and measures what it costs to read data through such checks. ADCE adds two things: policies generated from signed artefacts with machine-checked faithfulness, and measurement of the withdrawal path, meaning how long from a withdrawal arriving to queries no longer returning the data and to physical erasure.

See `docs/PRD.md` section 2 for the prior work this builds on. Do not claim novelty beyond what is stated there.
