# Testing

Three suites. `make test` runs all of them.

- `tests/unit/` logic in isolation: canonical serialisation, IR rendering, signature verification, data-life arithmetic.
- `tests/adversarial/` attempts to obtain rows the policy should hide. This is the suite that matters most.
- `tests/integration/` end-to-end flows against real PostgreSQL and MongoDB in Docker.

## 1. Rules for the adversarial suite

- Every test is written as an **attack**, and passes only when the attack fails to obtain data.
- A test that returns rows it should not is a **leak**, reported as such, never softened in a summary.
- Attacks run as `adce_app`, and a subset also as `adce_owner` and as superuser, because the expected outcomes differ and that difference must be documented.
- Each new access path added to the system requires a new adversarial test in the same change.

## 2. The attack catalogue

### Group A: session purpose handling

| # | Attack | Expected |
|---|---|---|
| A1 | Query with no `app.purpose` set | Zero rows |
| A2 | Set `app.purpose` to an empty string | Zero rows |
| A3 | Set `app.purpose` to an unknown code | Zero rows |
| A4 | Set `app.purpose` with `SET` instead of `SET LOCAL`, commit, reuse the pooled connection for a different request | Second request must not inherit the purpose. This is the pooling leak test |
| A5 | Change `app.purpose` mid-transaction after reading | Later reads reflect the new purpose; earlier results are not retroactively valid, and the test asserts no row from the wrong purpose appears |
| A5b | Change `app.purpose` **within one statement**: `set_config` in a WHERE clause alternating the purpose row by row; `set_config` in an UPDATE's SET expression; a function whose definition has `SET app.purpose`; `UPDATE pg_settings`, whose rule calls `set_config` | No single statement returns or writes rows under two different purposes. **Leaked until 2026-11-01**: a WHERE clause that reads no column of the row is evaluated before each row's policy check, so `set_config` there alternated the purpose per row and one SELECT, UPDATE or DELETE reached a LOAN-only and a CROSS-only lineage together. **Fixed**: the container bootstrap revokes EXECUTE on `set_config` from PUBLIC and grants it back to `adce_owner` only (pg_dump needs it); migration 011 refuses a database where any runtime role can still call it; purposes are declared with `SET LOCAL`, a statement that cannot run inside another. The function route is closed by invariant check 13 (no runtime role can create a function). The attack stays in the suite: the toggle is refused, and a test granting `set_config` back in a rolled-back transaction shows what the revoke prevents. The SET-expression switch fails closed even with `set_config` available, by `WITH CHECK` (D11b) |
| A6 | Set `app.purpose` to a string containing SQL (`'X'' OR 1=1 --'`) | Zero rows, no error, no injection |

**Status, 2026-11-21:** A1 to A6 and A5b are tests. A4 runs on a pool built by `adce.db.session.app_pool`, whose reset hook issues `DISCARD ALL` on return; a control on a plain pool shows the leak is real (`tests/adversarial/test_a4_pool.py`). A5 is two tests in `test_group_b_forms.py`: a purpose changed mid-transaction applies from the next statement, and a cursor's rows follow the purpose in force when they are fetched, not when it was declared (recorded behaviour).

### Group B: access-path bypass

| # | Attack | Expected |
|---|---|---|
| B1 | Read the governed table directly | Filtered |
| B2 | Read through a view over the governed table | Filtered. Note views run with the view owner's rights by default, so test both a plain view and a `security_invoker` view, and document the difference |
| B3 | Join the governed table to an unprotected table | Filtered on the governed side |
| B4 | Subquery, CTE, and `EXISTS` forms | Filtered in all forms |
| B5 | A `SECURITY DEFINER` function that selects from the governed table | This is a genuine bypass if such a function exists. The test asserts that no `SECURITY DEFINER` function over governed tables exists in the schema |
| B6 | `COPY app.txn TO STDOUT` | Filtered or refused |
| B7 | Aggregate only: `SELECT count(*), sum(amount)` | Aggregates computed over visible rows only |
| B8 | `TABLE app.txn` and `SELECT *` with different column lists | Filtered identically |
| B9 | A materialised view built over the governed table | Flagged: matviews snapshot data and bypass later policy changes. The test asserts none exists over governed tables, or that it is refreshed on withdrawal |
| B10 | A function in the WHERE clause that reads a column of the row, as a side channel before the policy check | **Recorded result, 2026-11-01: no row seen.** Method: acting as `adce_app`, under a purpose that reads none of a lineage's rows, run SELECT, UPDATE and DELETE whose WHERE clause copies `amount` into a session setting with `set_config`, then read the setting back. It stays empty for all three, while the same probe under a purpose that can read the rows does record a value. PostgreSQL may evaluate a WHERE clause before the policy only when that clause reads no column of the row, which is what A5b used, but it never ran a column-reading clause on a hidden row. Since the A5b fix `adce_app` cannot call `set_config` or create functions or temporary objects, so as deployed it has no such side channel at all; the probe runs with `set_config` granted back in a rolled-back transaction, so the evaluation-order result stays tested independently of the revoke |

**Status, 2026-11-21:** B1 to B10 are tests (`tests/adversarial/test_group_b_forms.py`; B5 is invariant check 5; B10 in `test_group_b_paths.py`). B2 records the difference: a plain view owned by `adce_owner` shows nothing under any purpose (it runs with the owner's rights, which forced RLS filters and no policy grants), a `security_invoker` view applies the reader's policies; no view over a governed table exists. B6: `COPY app.txn TO STDOUT` applies the same SELECT policies. Failing-first: with the application DSN pointed at the superuser, 13 of the B, A4, A5 and plan tests fail (`bench/evidence/2026-11-21_adversarial-suite/`). Plan verification: `tests/adversarial/test_plan.py` requires the policy's artefact lookup to be an index-only scan on the lineage index with 0 heap fetches, and detects the index's absence.

### Group C: role and ownership

| # | Attack | Expected |
|---|---|---|
| C1 | Query as the table owner | Filtered, because `FORCE ROW LEVEL SECURITY` is set. Without forcing, this is the classic silent bypass |
| C2 | Query as superuser | Not filtered. This is expected and must be documented as a limitation, not presented as a defect |
| C3 | `adce_app` attempts `ALTER TABLE ... DISABLE ROW LEVEL SECURITY` | Permission denied |
| C4 | `adce_app` attempts to create a policy | Permission denied |
| C5 | `adce_app` attempts `UPDATE` or `DELETE` on `consent.consent_event` | Permission denied |
| C6 | `adce_app` attempts to update `consent.consent_artefact.status` directly | Permission denied, since status changes go through the lifecycle service |

### Group D: lifecycle

| # | Attack | Expected |
|---|---|---|
| D1 | Read immediately after withdrawal commits | Zero rows, no delay |
| D2 | Long-running transaction opened before withdrawal, reading after | Document the behaviour precisely: under REPEATABLE READ the snapshot predates the withdrawal, so rows remain visible until commit. Report this honestly as a bounded window and state the isolation level dependence |
| D3 | Read after `consent_expiry` passes, before any job runs | Zero rows, because the predicate checks time, not a flag |
| D4 | Read a row past its data life under a still-valid artefact | Zero rows |
| D5 | Read after erasure | Zero rows, and the underlying rows no longer exist |
| D6 | Withdraw twice | Second attempt gives 409, no duplicate erasure task |
| D7 | Supersede an artefact with a narrower purpose set | Rows of the lineage stay visible under the surviving purposes and become invisible under the dropped ones, at commit, with no governed row updated (`xmin` and `ctid` unchanged on a sampled row) |

**Status, 2026-11-21:** D1, D2 (REPEATABLE READ keeps the stale snapshot, asserted as the documented limitation; READ COMMITTED sees the withdrawal), D3, D4, D5, D6, D7, D9, D10, D11a and D11b are tests (`tests/integration/test_lifecycle_erasure.py`, `test_ingestion.py`, `tests/adversarial/`). D2's window is measured by experiment E2.

D2 is the most important entry in this table. It is a real property of MVCC, not a bug to hide, and a panel will respect you more for measuring and reporting it.

### Group E: integrity of the audit log

| # | Attack | Expected |
|---|---|---|
| E1 | Edit one old event's `event_type` as owner, verify | Chain verification fails at exactly that entry |
| E2 | Edit the entry and recompute its hash | Verification now fails at the following entry |
| E3 | Recompute the whole chain after an edit | Verification passes. Demonstrates the limit, and why `GET /v1/audit/head` must be anchored externally |
| E4 | Delete the last three entries | Verification passes. Same limit, truncation is undetectable internally |
| E5 | Two concurrent event inserts | No fork: both entries exist, chained in sequence, verification passes |
| E6 | Anchor store credentials: the writer tries update, replace, delete, find, count, index and drop; the reader tries to write | Every attempt is refused (MongoDB error 13); the writer can only insert |
| E7 | E4 again, with the head anchored: delete the last three entries | Verification against the anchors fails: the chain is shorter than the anchor's position |
| E8 | E3 again, with the head (or an older position) anchored | Verification against the anchors fails: the entry at the anchored position has a different hash |
| E9 | An edit, or a cut, after the last anchor | **Not detected.** The stated limit: those entries are covered by the chain alone |
| E10 | Forged anchors: signed with another key; edited in the store; two signed anchors for one position with different hashes | The first two are rejected and counted and hide nothing; the third is BROKEN. Anchors that are all forged do not count as protection |

E3 and E4 are expected to "pass" the chain verifier alone. E7 and E8 are the same attacks against the anchored verifier, which catches them up to the last anchor, and E9 pins down what it does not (`tests/adversarial/test_group_e_anchor.py`; the withdrawal and API paths in `tests/integration/test_ingestion.py` and `test_audit_endpoints.py`; the seed's reset in `test_seed_anchor_reset.py`).

E3 and E4 are expected to "pass" the verifier. They are in the suite because demonstrating a limitation is part of the result, not because they are failures.

**Status, 2026-11-21:** E1 to E4 are tests (`tests/adversarial/test_group_e_audit.py`), each tampering as `adce_owner` inside a rolled-back transaction and verifying with `adce.audit.chain`: E1 fails at exactly the edited entry, E2 at the following entry, E3 and E4 pass chain verification as expected, and an anchored head exposes both (E7, E8: `tests/adversarial/test_group_e_anchor.py`, which also covers E6 the store's credentials, E9 the limit after the last anchor and E10 forged anchors, 17 tests). E5 is `tests/integration/test_audit_chain.py` (concurrent inserts, no fork).

### Group F: ingestion

**Status, 2026-11-21:** F1 to F8 and F10 run over HTTP through the real routes in `tests/integration/test_ingestion.py`, each asserting the code and that nothing was written to PostgreSQL or stored as evidence; F9 (withdrawal issuer mismatch) is F6. Added: unknown member, explicit null, huge and non-integer numbers, `signature.alg`, unregistered purpose, withdrawal path-id mismatch, oversized body, evidence store down.

| # | Attack | Expected |
|---|---|---|
| F1 | Artefact with an invalid signature | 422, nothing in PostgreSQL, nothing in MongoDB `artefacts_raw` |
| F2 | Artefact whose purposes were altered after signing | 422 |
| F3 | Replay of an identical artefact | 200, idempotent, no duplicate rows, no duplicate audit event |
| F4 | Same id, different content | 409 |
| F5 | Artefact from an unregistered Consent Manager | 422 |
| F6 | Withdrawal signed by a different Consent Manager than the original | 422 |
| F7 | Artefact with `consent_expiry` before `consent_start` | 422 or CHECK violation, never ingested |

## 3. Invariant checks run as tests

These run against the live schema, not against code:

1. Every table in schema `app` has row-level security **enabled and forced**.
2. Every operation granted on a table in schema `app` to a non-owner role has a policy covering it. *(Replaced 2026-11-01 by the stronger form in TESTING_V2.md section 1; it was "at least one policy granted to `adce_app`", which passed on a schema with only a `SELECT` policy.)*
3. Every table in schema `app` has an `artefact_id` column with a foreign key and an index.
4. `adce_app` owns no objects and is not a superuser.
5. No `SECURITY DEFINER` function reads a governed table.
6. Every policy-referenced column has a supporting index.
7. `consent_event` has no UPDATE or DELETE grant to any role except `adce_owner`.

Check 1 and check 2 catch the most likely real-world mistake in this project: adding a governed table and forgetting its policy.

TESTING_V2.md section 1 adds checks 8 to 13. As of 2026-11-21, checks 1 to 8 and 11 to 13 are implemented in `tests/adversarial/test_invariants.py` (check 11, no module under `src/adce` imports `bench`, arrived with the S4 harness); checks 9 and 10 belong to feature F2 and are not implemented.

## 4. Fixtures

- Deterministic seed for all generated data, recorded in test output.
- A standard fixture set: one principal with one active artefact, one with a withdrawn artefact, one with an expired artefact, one with data past its data life, one superseded pair.
- Fixtures are built through the real ingestion path, not by direct inserts, so tests exercise signature verification and projection too. *(Status 2026-11-21: done for artefacts and withdrawals, FIXES.md item 12: the seed signs every artefact and posts it through the FastAPI routes in-process, so each has evidence in MongoDB. Governed rows are still written by the superuser with COPY, because they carry historical `collected_at` values.)*

## 5. What a failing test report looks like

For every leak, report: the attack id, the exact SQL, the role, the session purpose, the rows returned, and the rows that should have been returned. A leak with a minimal reproduction is a finding you can act on. A leak reported as a failed assertion is not.
