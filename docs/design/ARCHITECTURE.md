# Architecture

## 1. Component map

```
        Consent Manager (simulated client)
                  |
                  |  signed artefact JSON over HTTP
                  v
        +---------------------------+
        |  Ingestion service        |   FastAPI
        |  - signature verification |
        |  - idempotency            |
        |  - projection             |
        +------+-------------+------+
               |             |
   raw doc     |             |  verified fields
               v             v
        +-------------+   +------------------------------------------+
        |  MongoDB    |   |  PostgreSQL                              |
        |  evidence   |   |                                          |
        |  (write     |   |  consent schema  -> policy compiler      |
        |   once)     |   |        |                 |               |
        +-------------+   |        |                 v               |
                          |        |          verifier (Z3)          |
                          |        |                 |               |
                          |        v                 v               |
                          |  governed data  <--  RLS policies        |
                          |        ^                                 |
                          |        |                                 |
                          |  lifecycle jobs (pg_cron)                |
                          |  audit log (hash chained)                |
                          +------------------------------------------+
                                     ^
                                     |  SQL, with SET LOCAL app.purpose
                                     |
                   Applications, reports, dashboards
```

The map shows the whole design. Section 2 says which parts are built.

## 2. Why each component exists

Status as of 2026-11-20. "Built" means code on `main` with passing tests; "designed" means specified here and not built.

| Component | Responsibility | Why not elsewhere | Status |
|---|---|---|---|
| Ingestion service | Receive, verify, store, project | Signature verification needs crypto libraries and should fail before any database write | Built (M2, 2026-11-21): `src/adce/ingest/service.py` behind `POST /v1/artefacts` and the withdrawal route, as `adce_ingest`; reconciliation built (`python -m adce.ingest.service reconcile`) |
| MongoDB | Immutable raw artefacts | The signature verifies only over the unaltered document, and its shape varies by issuer and will change when the official standard lands | Built: `artefacts_raw` holds every accepted artefact and withdrawal, byte for byte; `cm_messages` holds bounded rejection records |
| Consent schema | Normalised artefact state | Enforcement predicates must be indexable and joinable | Built |
| Policy compiler | Artefact to RLS predicate | Hand-written policies drift from the artefacts they are supposed to represent | Built: `semantics.py` renders the policies, `install.py` installs them and proves them before committing (M6) |
| Verifier | Prove the predicate matches the artefact | Generation without proof is unverified code generation | Built (M6, `src/adce/verifier/`): proves the policy text PostgreSQL stores against the specification with Z3; 20 implemented mutations detected (M11, with F1, and M15, with F5, included) |
| RLS policies | Filter every query | The only enforcement point no access path can bypass | Built: 24 forced policies on 4 governed tables |
| Lifecycle jobs | Erasure and expiry | Must run without an external request, since expiry has no requester | Built (M4, 2026-11-21): the erasure worker (`adce.lifecycle.worker`, a Python process holding the pepper) and the sweep (`consent.lifecycle_sweep()`, schedulable on pg_cron as `adce_lifecycle`; the development seed does not schedule it, because it would erase the seed's own fixtures) |
| Audit log | Tamper-evident history | Needed to demonstrate what happened after the fact | Hash chain built from the first event (migration 023); verification endpoints and the group E attacks are Tier 2 (M5) |

## 3. Request flows

### 3.1 Artefact arrival

1. `POST /artefacts` with signed JSON.
2. Resolve the issuing Consent Manager and its public key. Unknown issuer gives 422.
3. Verify the signature over the canonical document bytes. Failure gives 422 and nothing is stored.
4. Insert the raw document into MongoDB `artefacts_raw`. Document id is the artefact id.
5. Open a PostgreSQL transaction:
   - upsert `consent_artefact`, storing `source_doc_id`
   - insert `artefact_purpose` and `artefact_category` rows
   - insert a `GRANTED` (or `AMENDED`) event
   - enqueue a compile task
6. Commit. Return 201 with the artefact id and verification status.

Ordering matters: evidence is stored before projection, so a crash between the two leaves evidence without enforcement rather than enforcement without evidence.

### 3.2 Policy compilation

1. Worker picks up the compile task.
2. Compiler reads the artefact and emits a predicate in the internal policy IR.
3. Verifier encodes the artefact semantics and the predicate as SMT formulas and asks whether a row can satisfy the predicate but not the artefact, or the reverse.
4. `unsat` for both directions means faithful: install or refresh the policy, record `VERIFIED`.
5. `sat` means a counterexample exists: record `VERIFICATION_FAILED` with the counterexample, do not install, raise an alert.

Policies are parameterised by artefact state rather than one policy per artefact. See `docs/design/POLICY_COMPILER.md` section 4 for why, and when per-artefact specialisation is used instead.

### 3.3 Query

1. Application checks out a pooled connection as role `adce_app`.
2. Begins a transaction and issues `SET LOCAL app.purpose = '<code>'`.
3. Runs ordinary SQL.
4. PostgreSQL applies the policy predicate to every governed table referenced.
5. Rows not covered by an active, in-window artefact naming that purpose are not returned, and the application is not told how many were filtered.

### 3.4 Withdrawal

1. `POST /artefacts/{id}/withdraw` with a signed withdrawal artefact.
2. Verify as in 3.1, store raw.
3. In one transaction: set status `WITHDRAWN`, insert `WITHDRAWN` event, insert `erasure_task` with `due_at`.
4. Commit. From this point every new query excludes the data.
5. The lifecycle job later erases rows and inserts an `ERASED` event.

### 3.5 Expiry

Identical to 3.4 from step 3 onward, triggered by the scheduled job rather than by a request. Artefacts past `consent_expiry`, and rows past their data life, are detected by a periodic scan.

## 4. Enforcement design decisions

**Purpose carried as a session setting, not a query parameter.** A parameter can be forged by editing SQL. A `SET LOCAL` on the connection is set by infrastructure the query author does not control, and is cleared at transaction end.

**The purpose changes only between statements.** `SET LOCAL` is itself a statement, so it cannot run inside a query. The function that could, `set_config`, is not executable by any runtime role: the container bootstrap revokes it from PUBLIC and grants it back to `adce_owner` alone, because pg_dump calls it. Without that, `set_config` in a WHERE clause could switch the purpose row by row and one statement would read or write under two purposes (TESTING.md A5b). `SET` takes no bind parameters, so the session helper writes the code into the statement, after checking it against `^[A-Z_]{1,64}$` and quoting it with `psycopg.sql.Literal`; the quoting is tested as an injection surface. The code is not checked against `consent.purpose`, since an unknown purpose must be declarable and then return nothing (PRD FR3.4).

**Tag on the row, not in a side table.** Governed tables carry `artefact_id` directly. A side table would add a join inside a predicate evaluated per row. This is a deliberate departure from strict normalisation and is documented as such.

**Forced RLS and a non-owner application role.** PostgreSQL exempts a table owner from its own policies unless forced. Migrations run as `adce_owner`; the application connects as `adce_app`, which owns nothing.

**No caching anywhere in the decision path.** Withdrawal immediacy is the central property. Any cache introduces a window during which withdrawn data is still returned. This is also why the project can compare against caching approaches such as Sieve: the comparison is the point.

**Policies are installed by code, and installation is not an online operation.** Policies are rendered from `src/adce/compiler/semantics.py` and installed by `adce.compiler.install`, which `make migrate` runs after the SQL migrations (DECISIONS.md D8). Each install runs `DROP POLICY` and `CREATE POLICY` on every governed table in one transaction, which takes an `ACCESS EXCLUSIVE` lock on each table: every concurrent query on those tables waits until the install commits, and the install waits behind any open transaction that has touched them. This is the same objection POLICY_COMPILER.md section 4 raises against issuing DDL on every artefact arrival, and the reason installation happens at deployment and on compiler changes, never per artefact. The installer proves every policy before it commits, reading each one back from `pg_policy` so that what is proven is what the database stores, and refuses the whole set if any clause is not FAITHFUL (M6, built 2026-11-20). The locks are held for the length of the proof, about 0.2 seconds of solver time for all 24 policies.

## 5. Failure modes and responses

| Failure | Behaviour |
|---|---|
| Signature invalid | 422, nothing stored, `REJECTED` recorded in the ingestion log only |
| MongoDB unavailable | 503, no PostgreSQL write; evidence must exist before enforcement |
| Crash between evidence and projection | Reconciliation job finds raw documents with no artefact row and reprojects them |
| Verification fails | Policy not installed, artefact remains ingested but marked unenforceable, alert raised. Fail closed: with no installed policy, governed rows are not visible |
| Session purpose unset | Zero rows, no error (built and tested). The `MISSING_PURPOSE` metric is designed, not built |
| Erasure job fails mid-run | Tasks are idempotent and retried; partial erasure is safe because rows already deleted are skipped |
| Audit chain verification fails | Verification reports the first bad entry and stops; the system keeps running, since the log is evidence, not a control |

## 6. Deployment

Docker Compose with three services: `postgres` (with `pgcrypto` and `pg_cron`), `mongo`, and `api`. One shared network, named volumes for both databases. Service versions pinned exactly, because measurements must be reproducible.

PostgreSQL roles that exist (checked against `pg_roles` on 2026-11-20):
- `postgres`: the image's bootstrap superuser. Used by the container bootstrap, the seed loader and the superuser cases in the adversarial suite. Never used by the application. A superuser ignores forced RLS, which is why no ADCE role is one (attack C2)
- `adce_owner`: created by the container bootstrap, not a superuser; owns the schemas, runs migrations and the policy installer, is filtered by forced RLS like any other role, is never used by the application
- `adce_app`, migration `001`: `SELECT` and `DELETE` on governed tables, column-scoped `INSERT` (every column except `collected_at`, migration `018`) and column-scoped `UPDATE` (every column except `artefact_id`, `lineage_id` and `collected_at`, migration `009`), `SELECT` on consent tables, no ownership, not superuser
- `adce_lifecycle`, migrations `010`, `012`, `019`, `024` and `025`: `DELETE` and column-scoped `SELECT` (key, `lineage_id`, `collected_at`) on governed tables, no `INSERT` or `UPDATE` on them; in schema `consent`, `SELECT` only on the erasable predicate's inputs and the erasure queue, `SELECT (principal_id, cm_handle)` and `UPDATE (cm_handle)` on `data_principal` for handle pseudonymisation (DECISIONS.md D5, amended 2026-11-21), no access to `table_category`, `EXECUTE` on `consent.lifecycle_sweep()`; runs the erasure worker and the sweep; no ownership, not superuser
- `adce_ingest`, migration `022`: reads the signing registry and reference data; inserts principals, artefacts and their purpose and category rows, audit events and erasure tasks; updates only `consent_artefact.status`; no access to schema `app`; no ownership, not superuser (gate decision G2-12)

Roles built with the v2 features (2026-11-21): `adce_fence` (F1), `adce_auditor` (F5). `adce_constraint` (F2) was not needed: the schema has no global unique constraint for the class 3 trigger it was designed for (DECISIONS D10). F3 uses a service user of the key store, not a PostgreSQL role (D12).

Role added for the demonstration page (migration 033, 2026-11-21): `adce_demo`, a member of `adce_app` with INHERIT and without SET, so it has `adce_app`'s privileges and falls under the same policies, cannot switch role, and owns nothing. It runs the page's "Ask it yourself" SQL box, one statement at a time, rolled back unless applied. Nothing the application does uses it. It can still call functions PUBLIC may call (for example `pg_terminate_backend` on `adce_app` sessions, as `adce_app` itself can); narrowing that is Part B's work, before any public exposure.

## 7. What is deliberately not in the architecture

- No middleware proxy between applications and the database. A proxy can be bypassed by connecting directly, which is the weakness this design exists to avoid.
- No application-side consent library. If one existed, enforcement bugs would be masked by it.
- No message broker. Task queues live in PostgreSQL tables, which keeps the lifecycle transactional with the state it acts on.
