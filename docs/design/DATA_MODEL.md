# Data model

Normalisation notes are in section 6. Read them before changing the schema, because two departures from third normal form are intentional.

## 1. PostgreSQL: consent schema

```sql
CREATE SCHEMA consent;

CREATE TABLE consent.data_principal (
  principal_id   uuid PRIMARY KEY,
  cm_handle      text NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (cm_handle)
);

CREATE TABLE consent.consent_manager (
  cm_id            uuid PRIMARY KEY,
  name             text NOT NULL,
  registration_no  text NOT NULL UNIQUE,
  public_key_pem   text NOT NULL,
  registered_at    timestamptz NOT NULL DEFAULT now(),
  -- migration 013, SIGNING.md section 4: verification algorithm and key window
  sig_alg          text NOT NULL DEFAULT 'RS256' CHECK (sig_alg IN ('RS256', 'ES256')),
  key_valid_from   timestamptz NOT NULL DEFAULT now(),
  key_valid_to     timestamptz
);

CREATE TABLE consent.data_fiduciary (
  fiduciary_id   uuid PRIMARY KEY,
  name           text NOT NULL,
  is_significant boolean NOT NULL DEFAULT false
);

CREATE TABLE consent.purpose (
  purpose_code    text PRIMARY KEY,
  description     text NOT NULL,
  retention_days  integer NOT NULL CHECK (retention_days > 0)
);

CREATE TABLE consent.data_category (
  category_code  text PRIMARY KEY,
  description    text NOT NULL,
  is_sensitive   boolean NOT NULL DEFAULT false
);
-- The four codes are created by migration 016, not by the seed.

-- Migration 016 (DECISIONS.md D2): each governed table's category, total over
-- governed tables (invariant check 8). Read by the policy installer, which
-- renders condition 6 with the category as a literal; no policy reads it at
-- run time.
CREATE TABLE consent.table_category (
  schema_name   text NOT NULL,
  table_name    text NOT NULL,
  category_code text NOT NULL REFERENCES consent.data_category (category_code),
  PRIMARY KEY (schema_name, table_name)
);
-- app.customer CONTACT_DETAILS, app.account ACCOUNT_DETAILS,
-- app.txn BANK_TRANSACTIONS, app.loan_application LOAN_DETAILS

CREATE TYPE consent.artefact_status AS ENUM ('ACTIVE','WITHDRAWN','EXPIRED','SUPERSEDED');

CREATE TABLE consent.consent_artefact (
  artefact_id      uuid PRIMARY KEY,
  principal_id     uuid NOT NULL REFERENCES consent.data_principal,
  fiduciary_id     uuid NOT NULL REFERENCES consent.data_fiduciary,
  cm_id            uuid NOT NULL REFERENCES consent.consent_manager,
  consent_start    timestamptz NOT NULL,
  consent_expiry   timestamptz NOT NULL,
  data_life_days   integer NOT NULL CHECK (data_life_days > 0),
  status           consent.artefact_status NOT NULL DEFAULT 'ACTIVE',
  supersedes_id    uuid REFERENCES consent.consent_artefact,
  lineage_id       uuid NOT NULL,          -- root artefact of the supersession chain
  source_doc_id    text NOT NULL,          -- MongoDB _id, traceability
  content_digest   char(64) NOT NULL,      -- sha256 of the signing input (SIGNING.md 6a item 5);
                                           -- migration 002's inline comment said otherwise and is
                                           -- superseded by the column comment set in migration 020
  ingested_at      timestamptz NOT NULL DEFAULT now(),
  CHECK (consent_expiry > consent_start),
  -- migrations 014 and 015: data_life_days <= 36500; both window ends finite
  UNIQUE (artefact_id, lineage_id)         -- target of the governed rows' evidence FK
);

CREATE TABLE consent.artefact_purpose (
  artefact_id  uuid REFERENCES consent.consent_artefact ON DELETE CASCADE,
  purpose_code text REFERENCES consent.purpose,
  PRIMARY KEY (artefact_id, purpose_code)
);

CREATE TABLE consent.artefact_category (
  artefact_id   uuid REFERENCES consent.consent_artefact ON DELETE CASCADE,
  category_code text REFERENCES consent.data_category,
  PRIMARY KEY (artefact_id, category_code)
);

-- Migration 017 (SIGNING.md section 6a item 10), each a proof assumption:
-- at most 32 rows per artefact in artefact_purpose and 16 in
-- artefact_category, by constraint triggers that lock the parent artefact
-- row before counting; and purpose_code, category_code ~ '^[A-Z_]{1,64}$'.
```

### Indexes that the enforcement path depends on

```sql
-- the policy predicate joins artefact to purpose and filters on status and window
CREATE INDEX ON consent.consent_artefact (artefact_id, status);
CREATE INDEX ON consent.consent_artefact (status, consent_expiry);
CREATE INDEX ON consent.consent_artefact (principal_id);
-- artefact_purpose primary key already covers (artefact_id, purpose_code)

-- at most one ACTIVE artefact per lineage; also the enforcement lookup
CREATE UNIQUE INDEX consent_artefact_one_active_per_lineage
  ON consent.consent_artefact (lineage_id)
  INCLUDE (artefact_id, consent_start, consent_expiry, data_life_days)
  WHERE status = 'ACTIVE';
```

### Lineage (DECISIONS.md D4)

Every artefact in a supersession chain shares `lineage_id`, the root artefact's id. A root's `lineage_id` is its own `artefact_id`; an artefact with `supersedes_id` inherits the lineage of the artefact it supersedes. Trigger `consent_artefact_lineage` derives the value when it is omitted, rejects a supplied value that disagrees, and makes `lineage_id` and `supersedes_id` immutable. Governed rows are enforced by `lineage_id`, so superseding an artefact narrows or widens access without updating a governed row.

Adding a column to a policy predicate without adding its index is a performance regression that will show up directly in `make bench`.

## 2. PostgreSQL: lifecycle and audit

```sql
CREATE TYPE consent.event_type AS ENUM
  ('GRANTED','AMENDED','WITHDRAWN','EXPIRED','SUPERSEDED','ERASED',
   'COMPILED','VERIFIED','VERIFICATION_FAILED');

CREATE TABLE consent.consent_event (
  event_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  artefact_id  uuid NOT NULL REFERENCES consent.consent_artefact,
  event_type   consent.event_type NOT NULL,
  actor        text NOT NULL,
  payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
  occurred_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
  prev_hash    char(64) NOT NULL,
  hash         char(64) NOT NULL UNIQUE
);
CREATE INDEX ON consent.consent_event (artefact_id, event_id);

CREATE TYPE consent.task_status AS ENUM ('PENDING','RUNNING','DONE','FAILED');

CREATE TABLE consent.erasure_task (
  task_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  artefact_id  uuid NOT NULL REFERENCES consent.consent_artefact,
  reason       text NOT NULL CHECK (reason IN ('WITHDRAWAL','EXPIRY','DATA_LIFE')),
  queued_at    timestamptz NOT NULL DEFAULT now(),
  due_at       timestamptz NOT NULL,
  started_at   timestamptz,
  completed_at timestamptz,
  rows_erased  integer,
  status       consent.task_status NOT NULL DEFAULT 'PENDING',
  principal_id uuid REFERENCES consent.data_principal   -- migration 024: written by adce_ingest at withdrawal
);
CREATE INDEX ON consent.erasure_task (status, due_at);

-- retained after erasure; must not identify the principal
CREATE TABLE consent.processing_log (
  log_id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  artefact_digest   char(64) NOT NULL,   -- digest, not the artefact id
  purpose_code      text NOT NULL REFERENCES consent.purpose,
  query_fingerprint text NOT NULL,
  rows_returned     integer NOT NULL,
  logged_at         timestamptz NOT NULL DEFAULT now()
);
```

`processing_log` deliberately stores a digest rather than a foreign key, because the artefact row may itself be removed and the log must not become a way to re-identify an erased principal.

## 3. PostgreSQL: policy and verification records

```sql
CREATE TABLE consent.policy_version (
  policy_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  table_name     text NOT NULL,
  policy_name    text NOT NULL,
  predicate_sql  text NOT NULL,
  policy_ir      jsonb NOT NULL,          -- intermediate representation, see POLICY_COMPILER.md
  generated_from uuid REFERENCES consent.consent_artefact,   -- null for the generic policy
  created_at     timestamptz NOT NULL DEFAULT now(),
  installed      boolean NOT NULL DEFAULT false,
  UNIQUE (table_name, policy_name, created_at)
);

CREATE TABLE consent.verification_result (
  verification_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  policy_id       bigint NOT NULL REFERENCES consent.policy_version,
  outcome         text NOT NULL CHECK (outcome IN ('FAITHFUL','OVER_PERMISSIVE','UNDER_PERMISSIVE','UNKNOWN')),
  counterexample  jsonb,
  solver_ms       integer NOT NULL,
  checked_at      timestamptz NOT NULL DEFAULT now()
);
```

## 4. PostgreSQL: governed application schema (lending reference app)

```sql
CREATE SCHEMA app;

CREATE TABLE app.customer (
  customer_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  principal_id uuid NOT NULL REFERENCES consent.data_principal,
  full_name    text NOT NULL,
  phone        text NOT NULL,
  artefact_id  uuid NOT NULL REFERENCES consent.consent_artefact,
  collected_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.account (
  account_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  customer_id  bigint NOT NULL REFERENCES app.customer,
  account_type text NOT NULL,
  opened_on    date NOT NULL,
  artefact_id  uuid NOT NULL REFERENCES consent.consent_artefact,
  collected_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.txn (
  txn_id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  account_id        bigint NOT NULL REFERENCES app.account,
  amount            numeric(14,2) NOT NULL,
  txn_time          timestamptz NOT NULL,
  merchant_category text NOT NULL,
  artefact_id       uuid NOT NULL REFERENCES consent.consent_artefact,
  collected_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON app.txn (account_id, txn_time);

CREATE TABLE app.loan_application (
  application_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  customer_id      bigint NOT NULL REFERENCES app.customer,
  amount_requested numeric(14,2) NOT NULL,
  status           text NOT NULL,
  artefact_id      uuid NOT NULL REFERENCES consent.consent_artefact,
  collected_at     timestamptz NOT NULL DEFAULT now()
);
```

`collected_at` exists so data life can be evaluated per row rather than per artefact, which matters when data is collected over time under one long-lived consent. Every governed table constrains it to be finite and before 10000-01-01 (`<table>_collected_at_range`, migration 015), because the predicate adds to it per row (SIGNING.md section 6a item 8).

Every governed table also carries `lineage_id uuid NOT NULL` (migration 007), with:

```sql
CREATE INDEX ON app.txn (lineage_id, collected_at);     -- enforcement path
CREATE INDEX ON app.txn (artefact_id, collected_at);    -- evidence join
ALTER TABLE app.txn ADD FOREIGN KEY (artefact_id, lineage_id)
  REFERENCES consent.consent_artefact (artefact_id, lineage_id)
  ON DELETE NO ACTION;   -- never CASCADE: that would erase governed rows outside adce_lifecycle
```

`artefact_id` records which artefact authorised collection, and supersession never changes it. `lineage_id` is what the policy matches on. `adce_app` supplies both tags on `INSERT`, where the create predicate requires `artefact_id` to be the lineage's ACTIVE artefact, and can never `UPDATE` them, or `collected_at` (migration 009). The composite foreign key stops the two tags disagreeing. Every governed table needs both indexes and the foreign key.

## 5. MongoDB collections

| Collection | Document | Written when | Ever updated |
|---|---|---|---|
| `artefacts_raw` | `{_id: artefact_id, raw: <string>, received_at, cm_id, signature_valid}` | On receipt, before projection | Never |
| `cm_messages` | `{_id, kind, raw, raw_length, raw_sha256, source, received_at, outcome, error}` | Every inbound message including rejected ones. For a rejected one `raw` is truncated to the first N kilobytes (SIGNING.md section 3); `raw_length` and `raw_sha256` describe the whole | Never |
| `anchors` (in a **second** MongoDB, `mongo-anchor`, authentication on; database `adce_anchor`) | `{payload: {v, chainPosition, headHash, anchoredAt, reason}, signature, keyId}` | After a withdrawal commits (before the response) and on a timer when the head has moved | Never: the application's user has `insert` on this collection and nothing else |

The designed `audit_archive` collection (old entries copied to MongoDB) is **not built**; the anchors above are what was built against a rewritten chain and a cut tail.

`raw` is stored as the exact received string, not as parsed BSON, because the signature verifies over those bytes. Parsing and re-serialising would change key order and whitespace and break verification.

## 6. Normalisation notes

**In third normal form:**
- Purposes and categories are many-to-many with artefacts, resolved into `artefact_purpose` and `artefact_category` rather than repeated columns or delimited strings. This also makes the enforcement predicate an indexed equality test instead of string matching.
- Purpose descriptions and retention periods live in `purpose`, not repeated per artefact.
- Principal and Consent Manager attributes live in their own tables.

**Deliberate departures:**
1. **`artefact_id` and `lineage_id` on every governed row.** Could be a separate mapping table, but the predicate is evaluated per row on every query, so the join cost is unacceptable. `lineage_id` is also derivable from `artefact_id`, so storing it is a further departure, kept consistent by the composite foreign key. Documented as a normalisation versus performance trade-off.
2. **The artefact exists in both MongoDB and PostgreSQL.** Different roles: evidence versus working state. Linked by `source_doc_id` and `content_digest` so a projection can always be checked against its original.

## 7. Row-level security setup

```sql
ALTER TABLE app.txn ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.txn FORCE ROW LEVEL SECURITY;

-- installed by adce.compiler.install, rendered from src/adce/compiler/semantics.py;
-- shown here for reading only
CREATE POLICY txn_consent ON app.txn
FOR SELECT TO adce_app
USING (
  EXISTS (
    SELECT 1
    FROM consent.consent_artefact a
    JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id
    WHERE a.lineage_id = app.txn.lineage_id
      AND a.status = 'ACTIVE'
      AND clock_timestamp() >= a.consent_start      -- DECISIONS.md D7
      AND clock_timestamp() <  a.consent_expiry
      AND ap.purpose_code = current_setting('app.purpose', true)
      AND app.txn.collected_at + make_interval(days => a.data_life_days) > clock_timestamp()
      AND EXISTS (SELECT 1 FROM consent.artefact_category ac     -- condition 6, D2
                  WHERE ac.artefact_id = a.artefact_id
                    AND ac.category_code = 'BANK_TRANSACTIONS')
  )
);
```

Policies are never written by hand or in a migration (DECISIONS.md D8). `make migrate` applies the SQL migrations, then runs `adce.compiler.install`, which drops every policy on schema `app` and installs the ones rendered from `semantics.py` in one transaction. Tests fail if predicate text appears elsewhere in `src/` or `migrations/`, or if an installed policy differs from the rendering.

Every governed table carries six policies: four for `adce_app` and two for `adce_lifecycle`, 24 in all on the four governed tables:

| Policy | Command | Clause | Predicate |
|---|---|---|---|
| `<table>_consent` | SELECT | `USING` | `authorises_read` |
| `<table>_app_insert` | INSERT | `WITH CHECK` | `authorises_create` |
| `<table>_app_update` | UPDATE | `USING` and `WITH CHECK` | `authorises_read` |
| `<table>_app_delete` | DELETE | `USING` | `authorises_read` |
| `<table>_lifecycle_select` | SELECT, for `adce_lifecycle` | `USING` | `erasable` |
| `<table>_lifecycle_delete` | DELETE, for `adce_lifecycle` | `USING` | `erasable` |

`erasable` is the negation of `authorises_read` with the purpose condition removed: no purpose can read the row (DECISIONS.md D1). The lifecycle SELECT policy exists because PostgreSQL applies SELECT policies to a DELETE whose WHERE clause reads a column.

`authorises_create` is `authorises_read` plus the condition that the new row's `artefact_id` is the lineage's ACTIVE artefact (POLICY_COMPILER section 2, condition 7). So a session may insert, change or delete a row only in a lineage its declared purpose can read, a new row's evidence tag names the artefact authorising its collection, and an UPDATE cannot move a row out of a visible lineage into one the session may not see (DECISIONS.md D1, FIXES.md item 2). A write refused by `WITH CHECK` fails with `new row violates row-level security policy`; an UPDATE or DELETE aimed at rows the session cannot see affects zero rows.

Four details that must not be changed casually:

- `FORCE ROW LEVEL SECURITY`, or the table owner bypasses the policy.
- `current_setting('app.purpose', true)` returns NULL when unset, and `= NULL` matches nothing, so an undeclared purpose yields zero rows.
- The policy is granted `TO adce_app`, which owns nothing.
- Repeat the same pattern for every governed table. A new governed table without a policy is a silent data leak, so `make test` includes checks that every table in `app` has forced RLS (invariant check 1) and that every operation granted on it to a non-owner role has a policy (check 2, in the stronger form TESTING_V2.md section 1 specifies).

## 8. Audit chain mechanics

Canonical serialisation, fixed forever once chosen:

```
prev_hash || RS || artefact_id || RS || event_type || RS || actor || RS ||
jsonb payload text || RS || to_char(occurred_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')
```

where `RS` is `chr(30)`. `jsonb` is used rather than `json` because it normalises key order, which keeps the serialisation stable.

The insert trigger takes a transaction-scoped advisory lock before reading the tail row, so two concurrent events cannot both chain onto the same predecessor and fork the chain. *(As built, migration 023, 2026-11-21: the tail is a one-row table, `consent.audit_chain_head`, updated under the lock, because identity values are assigned before the trigger runs and so event_id order can differ from lock order; `UNIQUE (prev_hash)` makes a fork impossible; the trigger is SECURITY DEFINER so inserting roles need INSERT only.)*

Genesis entry uses `repeat('0',64)` as `prev_hash`.

**Anchors (built 2026-11-21, `src/adce/audit/anchor.py`).** A chain position is the entry's place along the `prev_hash` links from the genesis entry, found by walking, not read from a stored counter. An anchor is `{v: 1, chainPosition, headHash, anchoredAt, reason}` signed with ES256 over `"adce-anchor-v1:" || JCS(payload)` (RFC 8785), by a key kept in files (`seed/anchor_keys/`, `make anchor-keys`), never in PostgreSQL. Verification checks every anchor: one whose signature does not verify is rejected and counted; two valid anchors for one position with different hashes are BROKEN; a position beyond the chain's length is a cut tail; a different hash at an anchored position is a rewrite. The chain detects an edited or deleted entry at that entry; with anchors it also detects a rewrite from an edit onward and a cut tail, up to the last anchor. Open: entries after the last anchor, and an attacker who controls the database, the anchor store (admin credential included) and the key. The seed's reload restarts the chain, and also empties the anchors, with the admin credential.

**The withdrawal fence (F1, migration 027, built 2026-11-21).** `consent.withdrawal_fence (fence_id, artefact_id, lineage_id, fenced_at, fence_xid xid8, decided jsonb, processed_at, sessions_seen, sessions_actioned, action)`, no foreign key. A SECURITY DEFINER trigger on `consent_artefact` (`AFTER UPDATE OF status`, when the status becomes WITHDRAWN) writes one row with `pg_current_xact_id()`, so every path that withdraws fences. The role `adce_fence` has SELECT and a column-level UPDATE on it (`decided, processed_at, sessions_seen, sessions_actioned, action`), INSERT on `consent_event`, and nothing else; `pg_signal_backend` and `pg_read_all_stats` are granted by `make migrate` as the bootstrap superuser, `WITH INHERIT TRUE` because the role is NOINHERIT. `FENCED` is a new `event_type` (migration 026).

**The constraint registry (F2, migration 028, built 2026-11-21).** `consent.sealed_constraint (table_name, constraint_name, class, resolution, reason, undo_sql, registered_at)`: every constraint the planner touched, with why and the SQL that undoes it (for the tests). `adce_app` can read the first five columns. The analyser (`python -m adce.seal.analyser`) classifies every constraint on a governed table; `make seal-check` is invariant checks 9 and 10. The primary keys of the four governed tables are no longer insertable or updatable by `adce_app`; each of the three foreign keys between governed tables has an AFTER trigger `zz_f2_<constraint>` and a generated function `consent.f2_check_<constraint>()` beside it.

**The history of artefact state (F5, migrations 029 to 031, built 2026-11-21).** `consent.consent_artefact_history (history_id, artefact_id, lineage_id, status, consent_start, consent_expiry, data_life_days, sys_from, sys_to)`, `consent.artefact_purpose_history (artefact_id, purpose_code, sys_from, sys_to)` and `consent.artefact_category_history (artefact_id, category_code, sys_from, sys_to)`. System time is `sys_from` and `sys_to` (NULL while the version is still held), kept by SECURITY DEFINER triggers on the three tables; application time is the consent window each artefact version carries. One open version per artefact, purpose and category (partial unique indexes). A version closes at the later of the clock and its own `sys_from`, and its successor starts there (migration 034). The role `adce_auditor` has SELECT on the governed tables (through its own policy, `<table>_auditor_select`), the histories and `consent.table_category`, and nothing else. `AS_OF_DENIED` is a new `event_type` (migration 029). History starts at migration 030.

**Crypto-shredding (F3, migration 032, built 2026-11-21).** `consent.lineage_key (lineage_id, created_at, destroyed_at)`: metadata only, no key column; the wrapped data keys are in a key store outside PostgreSQL (`adce_keys.lineage_keys` on the second MongoDB). `consent.encrypted_column (table_name, column_name, reason)` designates `app.customer.national_id_enc` (bytea, nullable, AES-256-GCM). A SECURITY DEFINER trigger on `consent_artefact` marks the lineage's key destroyed when its status becomes WITHDRAWN. `adce_app` can read `lineage_key` and insert its `lineage_id`, and read and write the ciphertext column.

## 9. Grants

```sql
REVOKE ALL ON ALL TABLES IN SCHEMA consent, app FROM PUBLIC;

GRANT USAGE ON SCHEMA consent, app TO adce_app;
GRANT SELECT ON ALL TABLES IN SCHEMA consent TO adce_app;
GRANT SELECT, DELETE ON app.customer, app.account, app.txn,
      app.loan_application TO adce_app;
-- UPDATE is per column (migration 009): every governed column except
-- artefact_id, lineage_id and collected_at, which adce_app can never change
GRANT UPDATE (txn_id, account_id, amount, txn_time, merchant_category) ON app.txn TO adce_app;
-- INSERT is per column (migration 018): every governed column except
-- collected_at, which always takes its default. Likewise per table.
GRANT INSERT (txn_id, account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)
  ON app.txn TO adce_app;
-- consent.consent_event: no grant to adce_app. Migration 006 granted INSERT;
-- migration 021 revoked it, since nothing in an application writes audit events

-- adce_lifecycle (migration 010): targets and deletes, cannot read row contents
GRANT DELETE ON app.customer, app.account, app.txn, app.loan_application TO adce_lifecycle;
GRANT SELECT (txn_id, lineage_id, collected_at) ON app.txn TO adce_lifecycle;  -- likewise per table
-- consent: only the erasable predicate's inputs and the task queue (migration 012);
-- nothing on data_principal
GRANT SELECT (artefact_id, lineage_id, status, consent_start, consent_expiry, data_life_days)
  ON consent.consent_artefact TO adce_lifecycle;
GRANT SELECT ON consent.artefact_purpose, consent.artefact_category TO adce_lifecycle;
-- consent.table_category: no grant. The category is a literal in each policy,
-- so no role reads the table at run time (migration 019 revoked 016's grant)
GRANT SELECT, UPDATE ON consent.erasure_task TO adce_lifecycle;
GRANT INSERT ON consent.consent_event TO adce_lifecycle;
-- migration 024 (D5, amended 2026-11-21): the erasure worker targets a principal
-- by key and rewrites its handle, and reads nothing else of the table
GRANT SELECT (principal_id, cm_handle), UPDATE (cm_handle) ON consent.data_principal TO adce_lifecycle;
GRANT EXECUTE ON FUNCTION consent.lifecycle_sweep() TO adce_lifecycle;   -- migration 025

-- adce_ingest (migration 022, gate decision G2-12): projection and withdrawal; no access to app
GRANT SELECT ON consent.consent_manager, consent.data_fiduciary, consent.purpose, consent.data_category TO adce_ingest;
GRANT SELECT, INSERT ON consent.data_principal, consent.consent_artefact,
      consent.artefact_purpose, consent.artefact_category TO adce_ingest;
GRANT UPDATE (status) ON consent.consent_artefact TO adce_ingest;
GRANT INSERT ON consent.consent_event TO adce_ingest;
GRANT SELECT, INSERT ON consent.erasure_task TO adce_ingest;
GRANT INSERT, UPDATE ON consent.processing_log TO adce_lifecycle;
GRANT USAGE ON SCHEMA cron TO adce_lifecycle;
```

The application can neither append audit entries nor modify them (migration 021, invariant check 7c). Events are written by projection and withdrawal, as the owner, and by the lifecycle worker, which holds `INSERT` only. Nothing except the migration owner may update or delete `consent_event`.
