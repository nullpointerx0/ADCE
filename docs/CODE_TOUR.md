# ADCE viva code tour

Use the page at `http://127.0.0.1:8765/` with synthetic data. The order below is a talking order; panel names are the labels on the page. Line numbers refer to this branch. Applied migrations are historical records: do not edit them, because the migration runner checks their checksums.

## Schema and row security

**If they ask how the tables and roles are organized:** Open `migrations/001_roles_and_schemas.sql` at line 10 and point to `adce_app`, then the `consent` and `app` schemas at line 24. Open `migrations/002_consent_tables.sql` at line 41 for `consent.consent_artefact` and its purpose/category tables, and `migrations/004_governed_tables.sql` at line 3 for the governed customer, account, transaction and loan tables. The **Live database state** panel shows the running database.

**If they ask how a row remains tied to its evidence:** Open `migrations/008_lineage_fk_no_action.sql` at line 17 and point to the composite `(artefact_id, lineage_id)` foreign key. `migrations/007_lineage_key.sql`, `consent.artefact_lineage` at line 48, explains how the lineage is assigned. `NO ACTION` prevents a referenced parent being removed while dependent rows remain.

**If they ask who can see a row:** Open `migrations/005_row_level_security.sql` at line 14 and point to enabled and forced RLS. This migration contains the initial policies; `src/adce/compiler/install.py`, `install` at line 185, installs and verifies the generated policies used by the current system. `src/adce/compiler/semantics.py`, `authorised_sql` at line 152, assembles the consent predicates. `migrations/011_purpose_set_by_statement_only.sql` at line 16 checks that runtime roles cannot execute `set_config` inside a statement. The side-by-side **Loan service** and **Marketing dashboard** cards show the same query with different purposes.

## Signed ingestion

**If they ask how the system trusts consent:** In **Signed ingestion**, open `src/adce/ingest/signing.py`, `verify` at line 254, and point to schema checks, the registered manager key and issuer checks. Then open `src/adce/ingest/service.py`, `ingest_artefact` at line 87, and `project_artefact` at line 140: raw signed evidence is stored and verified consent is projected into PostgreSQL. The key, not an algorithm supplied by the document, determines signature verification.

## Purpose and query

**If they ask why the same query returns different rows:** Open `demo/ui/server.py`, `panels` at line 191, and point to the two purpose sessions. Open `src/adce/compiler/semantics.py`, `conditions_for` at line 102 and `authorised_sql` at line 152, to show how purpose, status, time, lineage and category contribute to authorization. In **Ask it yourself**, a preview runs a statement and rolls it back unless the user chooses to apply it.

## Verifier and counterexample

**If they ask how you prove the policy matches the rules:** In **The verifier**, open `src/adce/verifier/verify.py`, `verify_clause` at line 166. P is the policy read back from PostgreSQL; A is the separately written intended specification. Point to the two solver queries for `P AND NOT A` and `A AND NOT P`: a satisfiable result gives a counterexample; both unsatisfiable mean faithful under the modeled assumptions. `src/adce/verifier/encode.py`, `encode` at line 162, models SQL's true, false and unknown behavior. `src/adce/compiler/install.py`, `install` at line 185, rolls back the installation if verification is refused.

## Withdrawal and erasure

**If they ask what happens after withdrawal:** In **Withdraw consent, live**, open `src/adce/ingest/service.py`, `ingest_withdrawal` at line 185 and `apply_withdrawal` at line 233. Point to the transaction that changes status, writes the event and creates an erasure task. A new transaction is denied while an old snapshot may still see previous data; the panel demonstrates both.

**If they ask how deletion and old sessions are handled:** Open `src/adce/lifecycle/worker.py`, `claim` at line 127, and point to `FOR UPDATE SKIP LOCKED`; workers can claim different due tasks. `erase_task` at line 99 uses a transaction-local pepper and records the erasure. Open `migrations/027_withdrawal_fence.sql` at line 51 for `consent.withdrawal_fence_insert`, then `src/adce/lifecycle/fence_worker.py`, `run_once` at line 131: it records the decision before signalling old sessions. **Stale readers** illustrates the fence behavior.

## Audit and anchors

**If they ask how tampering is detected:** In **The audit chain**, open `migrations/023_audit_hash_chain.sql`, `consent.consent_event_chain` at line 39, and point to the stored previous hash and new hash. Open `src/adce/audit/chain.py`, `verify_rows` at line 73, for the independent walk; `src/adce/audit/anchor.py`, `verify_anchored` at line 317, compares signed external anchors with the chain. The chain alone cannot prove that its tail was not removed; anchors strengthen that check up to the last anchor.

## Scale and migration history

**If they ask what the scale results mean:** Open the **Overhead against rows read**, **People and purposes** and **Measured results** panels. These display recorded measurements and their limitations, not a new benchmark run. `demo/ui/index.html` at line 647 contains the Scale section.

**If they ask why migration files are frozen:** Open `src/adce/db/migrate.py`, `pending` at line 60 and `migrate` at line 85. Point to the checksum comparison and the ledger entry stored with each migration. New schema changes belong in new migrations; do not edit files already applied.
