# Fixes to apply to the existing repository

Ordered. Items 1 to 6 block later milestones and should land before M2 starts. Items 7 to 15 are corrections and tightening that can land alongside M2.

Every item states what is wrong, what to change, and how to know it worked. Where an item changes a specification document, change the document in the same commit as the code, because a document that disagrees with the code is worse than either being wrong alone.

Decision basis for items 1 to 6: DECISIONS.md.

---

## 1. Lineage key (D4) — do this first

Everything else touches the predicate, and this changes what the predicate is about.

**Wrong now:** condition 1 ties a row to one `artefact_id` and condition 2 requires that artefact ACTIVE, so superseding an artefact hides all its rows under all purposes. Test D7 expects the opposite.

**Change:**

```sql
-- consent side
ALTER TABLE consent.consent_artefact ADD COLUMN lineage_id UUID;
UPDATE consent.consent_artefact SET lineage_id = artefact_id WHERE supersedes_id IS NULL;
-- then resolve chains for the rest, root-first
ALTER TABLE consent.consent_artefact ALTER COLUMN lineage_id SET NOT NULL;
CREATE UNIQUE INDEX consent_artefact_one_active_per_lineage
  ON consent.consent_artefact (lineage_id) WHERE status = 'ACTIVE';

-- governed side, for each governed table
ALTER TABLE app.txn ADD COLUMN lineage_id UUID NOT NULL;
CREATE INDEX txn_lineage_collected ON app.txn (lineage_id, collected_at);
```

`lineage_id` on a superseding artefact is inherited from the artefact named in `supersedes_id`. Enforce it with a trigger or in the ingestion transaction, not by convention.

**Backfilling existing rows.** The owner is bound by forced RLS and has no UPDATE policy, so a plain backfill silently updates nothing. Do not make the migration refuse non-empty tables; un-force and re-force inside the one migration transaction:

```sql
ALTER TABLE app.txn NO FORCE ROW LEVEL SECURITY;
UPDATE app.txn SET lineage_id = ...;
ALTER TABLE app.txn FORCE ROW LEVEL SECURITY;
```

DDL is transactional in PostgreSQL, so a rollback restores forcing and there is no window in which a crash leaves enforcement off. Add a test asserting forcing is on for all four governed tables after the migration applies. Build this pattern now, while the seed is cheap to regenerate, because F4 adds `principal_id` and F3 changes column types, and those land when there is benchmark state you would rather keep.

**Composite foreign key.** A governed row's `(artefact_id, lineage_id)` references the artefact row, so the evidence tag and the enforcement tag cannot disagree. `ON DELETE NO ACTION`, explicit, never `CASCADE`: a cascade would delete governed rows whenever an artefact row went, which is a silent erasure path outside `adce_lifecycle` and outside every policy. Register the constraint in `consent.sealed_constraint` when F2 lands, since referential integrity checks bypass row security and this FK can therefore reveal a hidden artefact's existence.

`semantics.py` condition 1 becomes `r.lineage_id = a.lineage_id`. Add the at-most-one-ACTIVE-per-lineage invariant to the SMT assumptions alongside the existing CHECK-derived ones, or the solver will produce counterexamples the database cannot contain and they will look like real `OVER_PERMISSIVE` findings.

**Verify:** D7 passes with rows staying visible under a narrowed purpose set, and `xmin` on a sampled governed row is unchanged across the supersession, proving no re-tagging happened.

---

## 2. Write policies and the inserting application's artefact reference (D1)

**Wrong now:** `adce_app` holds `INSERT, UPDATE, DELETE` with no policies for them, so inserts fail and updates and deletes silently affect zero rows. Separately, nothing says where an inserting application gets the `artefact_id` to tag a row with.

**Change:** per governed table, three policies for `adce_app`. The `WITH CHECK` body is the read predicate, so derive it from `semantics.py` rather than writing it twice.

```sql
CREATE POLICY txn_app_insert ON app.txn FOR INSERT TO adce_app
  WITH CHECK ( <read predicate over NEW.lineage_id> );

CREATE POLICY txn_app_update ON app.txn FOR UPDATE TO adce_app
  USING      ( <read predicate> )
  WITH CHECK ( <read predicate> );

CREATE POLICY txn_app_delete ON app.txn FOR DELETE TO adce_app
  USING      ( <read predicate> );
```

Both `USING` and `WITH CHECK` on `UPDATE`, or an application can move a row from a lineage it may see into one it may not.

The application supplies `lineage_id` and `artefact_id` explicitly on insert. The `WITH CHECK` means it cannot tag a row to a lineage that does not authorise the purpose the session currently declares, so the tag is not forgeable in the way that matters.

**Verify:** new tests. An insert under a valid purpose succeeds; an insert naming a lineage whose artefact does not cover the declared purpose is rejected; an update moving a row to another lineage is rejected.

---

## 3. Lifecycle role (D1)

*As landed, superseded in two respects by the DECISIONS.md D1 amendment of 2026-11-01: the role also has a SELECT policy with the same predicate as its DELETE policy, since PostgreSQL applies SELECT policies to a DELETE whose WHERE reads a column, and its SELECT on governed tables is column-scoped to the key, `lineage_id` and `collected_at` rather than `ON ALL TABLES`.*

**Change:**

```sql
CREATE ROLE adce_lifecycle LOGIN PASSWORD :'lifecycle_password' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
GRANT USAGE ON SCHEMA app, consent TO adce_lifecycle;
GRANT SELECT, DELETE ON ALL TABLES IN SCHEMA app TO adce_lifecycle;
GRANT SELECT ON ALL TABLES IN SCHEMA consent TO adce_lifecycle;
GRANT SELECT, UPDATE ON consent.erasure_task TO adce_lifecycle;
GRANT INSERT ON consent.consent_event TO adce_lifecycle;
GRANT INSERT, UPDATE ON consent.processing_log TO adce_lifecycle;

CREATE POLICY txn_lifecycle_delete ON app.txn FOR DELETE TO adce_lifecycle
  USING ( <negation of the read predicate, ignoring session purpose> );
```

The negation ignores the session purpose deliberately: the lifecycle role deletes rows no purpose can see, so purpose is not part of its condition. Generate the negation from `semantics.py` so it cannot drift from the read predicate.

No `INSERT` or `UPDATE` on governed tables. The pg_cron job runs as `adce_lifecycle`.

**Verify:** new test D9. With an ACTIVE in-window artefact, `adce_lifecycle` deleting that lineage's rows affects zero rows. With the artefact WITHDRAWN, the same delete removes them. Also assert `adce_lifecycle` cannot insert into any governed table.

---

## 4. Signing (D3)

Implement SIGNING.md in full. Three code-level consequences worth calling out:

- Add an RFC 8785 JCS implementation and test it against the RFC vectors before anything depends on it.
- `consent.consent_manager` gains `sig_alg`, `key_valid_from`, `key_valid_to`.
- A second simulated Consent Manager with an ES256 key enters the seed, which both exercises algorithm selection and sets up feature F4.

**Verify:** test vectors V1 to V15 from SIGNING.md section 6. V5, V6 and V10 are the ones that matter most.

---

## 5. Category condition (D2)

**Wrong now:** condition 6 is omitted from the installed policies, which are therefore more permissive than the specification, and no test catches it because every seeded artefact covers every category.

**Change:**

```sql
CREATE TABLE consent.table_category (
  schema_name   TEXT NOT NULL,
  table_name    TEXT NOT NULL,
  category_code TEXT NOT NULL REFERENCES consent.data_category(category_code),
  PRIMARY KEY (schema_name, table_name)
);
```

Seeded by migration, total over governed tables, with the mapping confirmed in DECISIONS.md D2: `customer` to `CONTACT_DETAILS`, `account` to `ACCOUNT_DETAILS`, `txn` to `BANK_TRANSACTIONS`, `loan_application` to `LOAN_DETAILS`. The compiler reads it and emits the category conjunct.

Also correct POLICY_COMPILER.md section 2, which says condition 6 is "static per table, resolved at compile time rather than evaluated per row". Only half true, and the half that is wrong matters: the table's category is static, but the artefact's category set is not, so the conjunct is a runtime `EXISTS` over `consent.artefact_category` with a compile-time literal for the category. Reword to say that.

**Verify:** new invariant check 8 (every forced-RLS table in `app` has a `table_category` row) and new fixture state F6, an artefact whose category set omits `LOAN_DETAILS`, with a test asserting zero rows from `app.loan_application` and rows from the other three.

---

## 6. `clock_timestamp()` (D7)

Replace `now()` with `clock_timestamp()` in the predicate, defined once in `semantics.py`. Leave `t` universally quantified in the SMT encoding.

Add to the limitations section, in these words or close to them: this does not fix D2, which is MVCC snapshot isolation rather than clock choice. Feature F1 is what addresses D2.

**Verify:** test D3 passes with an artefact expiring inside a long transaction. Confirm with `EXPLAIN` that the planner has not folded the call.

---

## 7. Audit hash trigger, moved to M2

**Wrong now:** M2 must write `GRANTED` events but the hash-chain trigger is scheduled for M5, so M2 has to write placeholder hashes and backfill them, which means the chain's own history contains a period when it was not a chain.

**Change:** build the trigger in M2. It is small: an advisory lock keyed on a constant, a read of the last hash, a `sha256` over the canonical serialisation from DATA_MODEL section 8, the first entry chaining onto 64 zeros. M5 then contains only the verification side, the endpoints, group E and the archive.

The advisory lock must be taken before the read of the last hash, not after, or two concurrent inserts can both read the same predecessor and fork the chain.

**Verify:** 50 concurrent event inserts produce a single unbroken chain. Run it under `pytest-xdist` or with explicit threads, not sequentially, because a sequential test cannot fail this way.

---

## 8. Compile queue table

**Wrong now:** ARCHITECTURE 3.1 step 5 says "enqueue a compile task" and 3.2 says "worker picks up the compile task". No such table exists.

**Change:**

```sql
CREATE TABLE consent.compile_task (
  task_id     BIGSERIAL PRIMARY KEY,
  artefact_id UUID NOT NULL,
  enqueued_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  claimed_at  TIMESTAMPTZ,
  finished_at TIMESTAMPTZ,
  outcome     TEXT,
  attempts    INT NOT NULL DEFAULT 0
);
CREATE INDEX ON consent.compile_task (enqueued_at) WHERE finished_at IS NULL;
```

Claimed with `FOR UPDATE SKIP LOCKED`, which is the standard PostgreSQL queue pattern and keeps the queue transactional with the state it acts on, consistent with ARCHITECTURE section 7's rejection of a message broker.

**Verify:** two workers against one queue process each task once.

---

## 9. Cache arm isolation (D6)

Move the cache comparison out of `src/adce/` into `bench/sim/cache_sim.py`, operating on a recorded event trace. Reword EVALUATION E2 to describe a simulated arm, and label every resulting figure and table "simulated" in the caption and the axis label.

**Verify:** a CI check that no module under `src/adce/` imports anything under `bench/sim/`, and that the string `cache` does not appear in the enforcement path. The second is crude and will need an allowlist for incidental matches, which is fine.

---

## 10. FR4.5 rewording and erasure scope (D5)

**Wrong now:** FR4.5 claims the retained record "does not identify the principal" while `data_principal.cm_handle`, the artefact row, its `consent_event` entries and the raw MongoDB document all persist.

**Change:**

- Reword FR4.5: the retained record contains no plaintext identifier and no linkage to the principal that is reversible without the deployment pepper.
- At erasure, replace `cm_handle` with `'erased:' || encode(hmac(cm_handle, :pepper, 'sha256'), 'hex')`. The pepper comes from the environment and is never stored in the database.
- `processing_log.query_fingerprint` stores a hash of the normalised query shape with literals stripped before hashing, never the query text.
- Add to PRD section 7, out of scope, a statement that consent evidence is retained after erasure, with the reason: the Act requires both erasure of personal data and retention of records of processing, and the consent artefact is the record. Do not present this as resolved.

**Verify:** a test that greps the whole PostgreSQL database and the MongoDB collection for the principal's plaintext handle after erasure, and finds it only in the raw evidence document, which is the one documented exception.

---

## 11. Invariant check 2 is too weak to catch item 2

**Wrong now:** check 2 requires "at least one policy" on each governed table, which passes on a table with only a `SELECT` policy, which is exactly the state the write-path gap leaves the schema in.

**Change:** check 2 requires, for each governed table, a policy covering every operation granted to every non-owner role on that table. Read the grants from `information_schema.role_table_grants` and the policies from `pg_policy`, and fail on any granted operation with no policy.

**Verify:** the check fails on the current schema before item 2 lands and passes after. Demonstrate that, in a rolled-back transaction, the way checks 1, 2, 3 and 6 were already demonstrated.

---

## 12. Rebuild the seed through ingestion

**Wrong now:** seeded artefacts have `source_doc_id = 'seed:<id>'`, no MongoDB evidence and no verified signature, which conflicts with invariants 5 and 9 and with TESTING section 4.

**Change:** the seed generator signs each artefact with the appropriate Consent Manager key and posts it through the real ingestion path. Determinism is preserved by deriving both the data and the key material from the recorded seed.

**Verify:** the fingerprint assertion still holds (205 principals, 206 artefacts, 9,401 transactions, or whatever the numbers become after the second Consent Manager enters; on 2026-11-20 `make seed` gives 206 principals, 207 artefacts and 9,396 transactions), and every artefact has a MongoDB document and a verification result.

---

## 13. Remove the committed test private key

`git rm --cached seed/keys/test_cm_private.pem`, add `seed/keys/` to `.gitignore`, add `make keys`, and **generate new key material** rather than re-committing the same key as ignored, because the old key is in the git history permanently. `make seed` fails with a message pointing at `make keys` when keys are absent.

**Verify:** a clean clone, `make keys && make up && make migrate && make seed && make test` passes, and `git ls-files seed/keys` is empty.

---

## 14. Document corrections

- ROADMAP M1 and M3: record what M1 actually delivered, since forced RLS, the hand-written policies, the supporting indexes, attacks A1 to A3, A6 and C1 to C6, pg_cron, pgcrypto and `/v1/health` all landed early. M3's remaining scope is A4, A5, group B and the plan checks, plus items 2, 3 and 5 above.
- ARCHITECTURE section 6: list the roles *(corrected 2026-11-20: four exist, `postgres`, `adce_owner`, `adce_app` and `adce_lifecycle`; `adce_fence` and `adce_auditor` are designed for features F1 and F5 and not built)*, note that `postgres` is the bootstrap superuser rather than `adce_owner`, and record why: a superuser ignores forced RLS, which would have made attack C1 meaningless.
- ARCHITECTURE section 4 and the API document: record how the purpose is set. *(Corrected 2026-11-20. This bullet originally said to use `set_config(..., true)` instead of `SET LOCAL`. That was reversed by the A5b fix: `set_config` can switch the purpose row by row inside one statement, so the container bootstrap revokes it from every runtime role and migration 011 refuses a database where a runtime role can call it. The purpose is set with `SET LOCAL app.purpose = '<code>'`; since `SET` takes no bind parameters, `src/adce/db/session.py` checks the code against `[A-Z_]{1,64}` and quotes it with `psycopg.sql.Literal`, and the quoting is tested as an injection surface. ARCHITECTURE section 4 records this.)*
- API.md section 1: replace with a reference to SIGNING.md, and add the two new error codes.
- POLICY_COMPILER.md section 2: the condition 6 correction from item 5, and condition 1 becoming lineage-based from item 1.

---

## 15. CI

Confirm the workflow has actually run on GitHub, then tick the last M1 box. Until a run has been observed, the invariant checks are passing locally only, which is not the same claim.
