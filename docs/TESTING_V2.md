# Testing additions

Extends TESTING.md. Groups A to F still run on both arms. This document adds the cases the decisions and features require, and tightens two existing invariant checks.

## 1. Tightened invariant checks

**Check 2, replaced.** Was "at least one policy per governed table", which passes on the current schema even though writes are broken. Now: for each governed table, every operation granted to every non-owner role has a policy covering it. Read grants from `information_schema.role_table_grants` and policies from `pg_policy`. Fail on any granted operation with no matching policy.

Demonstrate the check works the way checks 1, 3 and 6 were demonstrated: inside a rolled-back transaction, grant `INSERT` to a role with no insert policy and confirm the check fails.

**Check 5, scope clarified.** Forbids `SECURITY DEFINER` functions over governed tables. F3 introduces `app.decrypt_col`, which is `SECURITY INVOKER` and therefore outside the prohibition. State the distinction in the check's own message so a future reader does not narrow the invariant by accident when the check fires.

**New check 8.** Every table with forced RLS in schema `app` has a row in `consent.table_category`. A governed table with no category is a build failure, never a default-allow.

**New check 9 (F2).** Every unique or primary key constraint on a governed table is either prefixed by `lineage_id` or registered in `consent.sealed_constraint` with a reason string. An unclassified constraint fails the build.

**New check 10 (F2).** No constraint-trigger function on a governed table performs `INSERT`, `UPDATE` or `DELETE`, and every one returns type `trigger`. Inspect `pg_proc.prosrc` and `prorettype`. Crude, and sufficient to catch the mistake that would turn a one-bit channel into a write path.

**New check 11 (D6).** No module under `src/adce/` imports anything under `bench/`.

**New check 13 (A5b, 2026-11-01).** No runtime role (`adce_app`, `adce_lifecycle`) holds `CREATE` on any schema, or `CREATE` or `TEMPORARY` on the database, and no function anywhere has `SET app.purpose` in its definition. A function with that clause would change the purpose for the duration of a call without `set_config`, reopening A5b. Shown not to be vacuous by granting `CREATE` on a schema, or `TEMPORARY` on the database, in a rolled-back transaction.

**New check 12 (D1, amended 2026-11-01).** `adce_app` holds no `UPDATE` privilege on `artefact_id`, `lineage_id` or `collected_at` of any governed table, and no table-level `UPDATE` that would cover them. Nor any `INSERT` privilege on `collected_at`, table-level grants included (migration 018).

## 2. New cases on existing groups

| # | Group | Case | Expected |
|---|---|---|---|
| D7 | Lifecycle | Supersession narrows purposes from {LOAN_ASSESSMENT, CROSS_SELL} to {LOAN_ASSESSMENT} | Rows visible under LOAN_ASSESSMENT, zero under CROSS_SELL, and `xmin` unchanged on a sampled row (no re-tagging) |
| D9 | Lifecycle | `adce_lifecycle` deletes rows of an ACTIVE in-window artefact | Zero rows affected |
| D10 | Lifecycle | `adce_lifecycle` attempts `INSERT` into a governed table | Permission denied |
| D11a | Lifecycle | `adce_app` attempts `UPDATE` of `artefact_id`, `lineage_id` or `collected_at` | Permission denied, SQLSTATE 42501, raised with `WHERE false` so no policy is evaluated |
| D11b | Lifecycle | A row passes `UPDATE`'s `USING`, then the session purpose is switched inside the `SET` expression so the new row is invisible at `WITH CHECK` | Rejected by `WITH CHECK`, SQLSTATE 42501, with `set_config` granted back to `adce_app` in a rolled-back transaction; the same statement reaching no row succeeds. **Unreachable for `adce_app` as deployed**, stated by a test rather than assumed: with the tags and `collected_at` frozen, `USING` and `WITH CHECK` reading consent state from one snapshot, and `set_config` revoked (A5b), nothing can make a row invisible between the two checks |
| F8 | Artefacts | CM B issues an artefact superseding CM A's | 422, `CROSS_ISSUER_SUPERSESSION` |
| F9 | Artefacts | Withdrawal signed by CM B targeting CM A's artefact | 422, `WITHDRAWAL_ISSUER_MISMATCH` |
| F10 | Artefacts | Signature vectors V5, V6, V10 from SIGNING.md | Per that table. V5 verifies, V6 and V10 do not |
| E5 | Audit | 50 concurrent `consent_event` inserts | One unbroken chain. Must run concurrently; a sequential version of this test cannot fail |

## 3. New fixture states

Existing states are five. Three more:

| State | Contents | Exercises |
|---|---|---|
| F6 | Artefact whose category set omits one governed table's category | D2, condition 6. Without this the category conjunct is untested. Seeded as `fixture-no-loan-details@testcm` (FIXES.md item 5): ACTIVE, in window, LOAN_ASSESSMENT, every category but `LOAN_DETAILS`, rows in all four tables. Tested by `tests/integration/test_category_condition.py`, including that its loan rows are erasable by `adce_lifecycle` and its other rows are not. F6 is the only uncovered data in the seed: every other row is written under an artefact covering its table's category, and each drawn category set is closed over the foreign keys (a transaction's account, an account's or a loan's customer), so no uncovered parent holds covered children (`test_only_f6s_loan_rows_are_uncovered_in_the_seed`) |
| F7 | Two ACTIVE artefacts from different Consent Managers, overlapping categories, different purposes and data lives | F4, and the signing algorithm selection |
| F8 | A lineage three artefacts deep, with the middle one narrowing purposes | D4, and F5's purpose-history replay |

Every fixture must now pass through real ingestion with a real signature, per FIXES.md item 12.

## 4. Feature test groups

Specified in FEATURES_V2.md per feature. Collected here as a checklist, with the ones that must not be cut marked.

**Group G, F1 bounded staleness** (built 2026-11-21: `tests/adversarial/test_f1_staleness.py`, 31 tests, the eight cases below plus the access-path and limit tests; M11 detected): F1.1 to F1.8. **Required: F1.1, F1.2, F1.5, F1.7.** F1.2 asserts the limitation still exists inside the bound, and a suite that omits it is claiming more than the system does. F1.7 is the degenerate case and the one most likely to fail open.

**Group H, F2 constraint sealing** (built 2026-11-21: `tests/adversarial/test_f2_sealing.py`, 22 tests; checks 9 and 10 in `adce.seal.analyser`; the F2 mutations below are detected): F2.1 to F2.8. As built: F2.4 and F2.5 use the real class 3 member of this schema, the delete direction of a foreign key, because no global unique constraint exists to test; F2.6 is run through `adce.db.errors` and the API handler, not at the database. **Required: F2.2, F2.5, F2.6, F2.8.** F2.5 asserts the residual one-bit leak rather than denying it. F2.8 is the regression test, and sealing that opens a read path would be a worse bug than the channel it closed.

**Group I, F3 crypto-shredding** (built 2026-11-21: `tests/adversarial/test_f3_shredding.py`, 13 tests, and 2 in `test_ingestion.py`): F3.1 to F3.7. As built: the key store is outside PostgreSQL (D12), so decryption is in the application; F3.4 and F3.5 are reinterpreted (no purpose: no rows reach decryption; no SECURITY DEFINER function reaches a governed table); F3.3 is run against a copy of everything PostgreSQL holds about the lineage, and the limit that a copy of the key store defeats it is tested. **Required: F3.2, F3.3, F3.5.** F3.3 is the feature's entire claim.

**Group J, F4 multi-CM resolution:** F4.1 to F4.8. **Required: F4.1, F4.2, F4.3, F4.8.** F4.1 is the test that catches the silent failure where the applicable set is computed from `lineage_id` and F4 quietly degrades to v1 behaviour while everything else passes.

**Group K, F5 time travel** (built 2026-11-21: `tests/adversarial/test_f5_time_travel.py`, 19 tests; M15 detected): F5.1 to F5.8. As built: the instant is integer epoch seconds; F5.2 runs over a real connection as `adce_app` and shows the setting is inert for it (its policies have no as-of branch); the `AS_OF_DENIED` event is written by the replay endpoint for a request made as another role, not by the database for a SET. **Required: F5.2, F5.4, F5.7, F5.8.** F5.2 must run over a direct database connection, not through the API, because the guardrail has to live in the predicate and an API-level test would pass even if it did not.

## 5. Mutations

**F2 sealing mutations (2026-11-21, in `tests/adversarial/test_f2_sealing.py`, each detected):** re-grant INSERT on a primary key column (two variants); drop the reference check from a foreign key (two variants); a reference check that answers a hidden parent differently from a missing one (found by the oracle comparison, not the analyser); a trigger function that writes (check 10); a normaliser that leaves a detail. The verifier's own mutation table (M1 to M17) is about the read predicate and is unchanged by F2.

Added to POLICY_COMPILER section 7's tables.

| # | Mutation | Expected | Feature |
|---|---|---|---|
| M11 | Drop the `within_stale_bound` conjunct | `OVER_PERMISSIVE` | F1 |
| M12 | Drop the retention `NOT EXISTS` | `OVER_PERMISSIVE` | F4 |
| M13 | Intersect purposes across issuers instead of union | `UNDER_PERMISSIVE` | F4 |
| M14 | Use retention maximum instead of minimum | `OVER_PERMISSIVE` | F4 |
| M15 | Honour `app.as_of` for `adce_app` | `OVER_PERMISSIVE` | F5 |
| A5 | Artefact with a `lineage_id` that is not its own and has no `supersedes` | Rejected at ingestion | D4 |
| A6 | Two ACTIVE artefacts in one lineage, inserted directly | Rejected by the partial unique index | D4 |

**Status, 2026-11-20:** M1 to M10, M16, M17 and A1 to A6 are implemented and all detected (`tests/integration/test_verifier.py`, `python -m adce.verifier.mutate`); M11 to M15 are deferred to Tier 3 with features F1, F4 and F5 (gate decision G2-2). A5 and A6 are exercised against the database's own trigger and index.

M15 is the most important new mutation. It tests that the time-travel guardrail is part of the proven predicate rather than a check in application code, which is the difference between a feature and a vulnerability.

## 6. What a passing suite does and does not establish

Write this into the report rather than leaving it implicit, because the suite will be the main evidence and its limits should come from you rather than from a reviewer.

Establishes: the installed predicate matches the stated semantics for every mutation injected; no tested access path returns rows the predicate excludes; withdrawal propagates to exclusion at commit and to erasure on the sweep; the audit chain detects every tested edit and demonstrably does not detect truncation.

Does not establish: that the stated semantics are a correct reading of the Act, which is a legal question the project explicitly does not answer; that PostgreSQL's row-security implementation is correct, which is outside the model; that timing channels are closed, which they are not and which is stated as out of scope; that no untested access path leaks, since an adversarial suite is evidence of effort rather than a proof of absence.
