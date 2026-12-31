# ADCE v2: five additional features

## 0. How to read this, and what v2 is for

v1 is the baseline described in the original nine documents, with the DECISIONS.md fixes applied. v2 is v1 plus the five features below. The two are built from the same repository on separate tags, measured by the same harness on the same seed and hardware, and compared. The comparison protocol is in EVALUATION_V2.md.

The point of the comparison is not that v2 is better. v2 will be slower on reads, larger on disk, and slower to ingest. The point is to state what the extra cost buys, in measured terms, for five properties that v1 cannot provide at all. A result of the form "bounding the stale-read window to 5 seconds costs 11% read latency" is a finding. "v2 is better" is not.

Each feature is specified under the same headings, and the headings exist because they are the questions that get asked about this kind of work:

- **What it does** in one paragraph.
- **The gap it closes**, with the prior work it must be positioned against, and an honest novelty estimate.
- **Mechanism**, concretely enough to implement.
- **Schema and code changes.**
- **Effect on the faithfulness proof**, because three of the five change the IR and therefore change the project's main contribution.
- **Tests.**
- **What it costs.**
- **How it fails**, and what to do when it does.

### Priority

| Feature | Novelty | Complexity | Recommendation |
|---|---|---|---|
| F1 Bounded staleness enforcement | High | High | Core. Do not cut |
| F2 Constraint channel sealing | High | Medium-high | Core. Cheapest strong result in the set |
| F5 Authorisation time travel | Medium-high | Medium | Core. Best demo, lowest risk |
| F4 Multi-Consent-Manager reconciliation | High | Medium-high | Stretch. Cut first if weeks run short |
| F3 Per-principal crypto-shredding | Low-medium | High | Stretch. Cut second. Keep only if the backup limitation becomes the reviewer's main objection |

Cutting F3 or F4 does not invalidate the comparison, because each feature is measured on its own axis. Cutting F1 or F2 does, because they are the two that produce a number v1 cannot produce.

---

## F1. Bounded staleness enforcement (the D2 answer)

### What it does

In the baseline, a transaction that began before a withdrawal committed keeps returning the withdrawn rows until it ends. Under REPEATABLE READ this is unbounded: a reporting query running for forty minutes serves withdrawn data for forty minutes, and the predicate cannot notice, because the predicate's own lookup of `consent_artefact` is served from the same stale snapshot. F1 replaces that unbounded window with a declared bound, enforced in two independent places, and makes the bound a measured quantity rather than a hope.

This is the single most important feature in the set, because withdrawal immediacy is the project's central claim and D2 is the one case where the baseline cannot deliver it.

### The gap it closes

Konstantinidis et al. (PVLDB 15(2), 2021) compute consent-abiding answers by query rewriting and evaluate correctness and overhead on a fixed consent state. Sieve (arXiv 2511.14629) adds caching and policy selection, and caching makes the staleness question worse rather than better, which the paper is explicit about as a trade. The compliance-policy study (arXiv 2604.15861) analyses how structural policies interact with the query planner. None of the three measures or bounds the interval during which an in-flight reader still sees revoked data, and none treats snapshot isolation as part of the enforcement model. The web-measurement work (arXiv 2411.15414) found 22 of 136 sites still showing positive consent after revocation, which is the same phenomenon observed from the outside without a mechanism attached.

Novelty: high. The mechanism itself is not exotic, which is the point; the contribution is naming snapshot staleness as a consent-enforcement problem, bounding it, and measuring it.

Be careful about one thing. Do not claim to have invented bounded staleness, which is a standard idea in replicated systems. Claim: identifying MVCC snapshot age as an unbounded consent-exposure window in in-database consent enforcement, and bounding it with a mechanism whose cost is measured.

### Mechanism

Two independent mechanisms, because neither is sufficient alone.

**Mechanism 1: in-predicate staleness bound (fails closed, needs no cross-snapshot read).**

A conjunct is added to the read predicate:

```sql
clock_timestamp() - transaction_timestamp() <= current_setting('app.max_stale_seconds')::interval
```

The predicate cannot detect *this particular* withdrawal from a stale snapshot, because the fence record would itself be invisible. So it does not try. Instead it refuses to serve governed rows from any snapshot older than the declared bound, whether or not a withdrawal happened. A transaction that outlives its bound starts returning zero rows from governed tables, which is the fail-closed behaviour the project already commits to for a missing purpose.

This is the honest form of the mechanism and it is the one that goes in the predicate, because it needs nothing outside MVCC.

**Mechanism 2: fence worker (bounds the actual exposure, not just the predicate).**

Mechanism 1 stops the stale transaction reading *more* rows, but rows it already read are already in the application. So a second, out-of-band mechanism acts on the sessions themselves.

On withdrawal commit, the transaction inserts a fence row:

```sql
INSERT INTO consent.withdrawal_fence (lineage_id, fenced_at, fence_xid)
VALUES (:lineage, clock_timestamp(), pg_current_xact_id());
```

A worker, running as a role with `pg_signal_backend`, polls `consent.withdrawal_fence` for unprocessed fences. For each, it reads `pg_stat_activity` and finds backends whose `backend_xmin` is older than `fence_xid` and whose role is `adce_app`. Those are exactly the sessions whose snapshots predate the withdrawal. For each it either cancels (`pg_cancel_backend`) or terminates (`pg_terminate_backend`), governed by `app.fence_action`, and records the action in the audit log as a `FENCED` event.

The worker does not need to know which rows the session is reading. Terminating a session whose snapshot predates the withdrawal is conservative: it may kill sessions reading nothing relevant. That false-positive rate is itself a measurement, reported as "sessions fenced per withdrawal, and the share of them that had touched the withdrawn lineage", the second number obtained from `processing_log`.

**Sharper variant, if `track_commit_timestamp` is on.** With commit timestamps available, the worker can order fences against snapshot ages precisely rather than by xid comparison alone, which matters when xid wraparound is in play. Enable it in the custom image and note the cost: it adds a small per-transaction write. Measure with it on, since all arms must match.

### Schema and code changes

```sql
CREATE TABLE consent.withdrawal_fence (
  fence_id     BIGSERIAL PRIMARY KEY,
  lineage_id   UUID NOT NULL REFERENCES consent.consent_artefact_lineage(lineage_id),
  fenced_at    TIMESTAMPTZ NOT NULL,
  fence_xid    XID8 NOT NULL,
  processed_at TIMESTAMPTZ,
  sessions_seen     INT,
  sessions_actioned INT
);
CREATE INDEX ON consent.withdrawal_fence (processed_at) WHERE processed_at IS NULL;
```

- Role `adce_fence`: `LOGIN`, no superuser, granted `pg_signal_backend` and `pg_read_all_stats`. It needs neither `SELECT` nor `DELETE` on governed tables, which keeps it outside the data path entirely.
- GUC defaults: `app.max_stale_seconds = '5s'`, `app.fence_action = 'cancel'`. Both settable per arm by the harness.
- New conjunct kind `within_stale_bound` in the IR, with `to_sql()` and `to_smt()`.
- `src/adce/lifecycle/fence_worker.py`.

### Effect on the faithfulness proof

The new conjunct is a function of session state, not of the row, so in the SMT encoding it is a fresh Boolean `stale_ok` constrained by `stale_ok <=> (t - t_begin <= max_stale)` with `t >= t_begin`. The artefact formula gains the same term, because the semantics now say an artefact authorises a row only to a session within its staleness bound. Both sides gain it, so a faithful policy stays faithful, and dropping the conjunct from the compiler becomes a new detectable mutation.

Add mutation M11: drop `within_stale_bound`, expect `OVER_PERMISSIVE`.

One honest caveat for the report: the proof says the installed predicate matches the stated semantics. It does not say the stated semantics bound real exposure, because mechanism 2 lives outside the predicate. The bound on real exposure is an empirical result from E2b, not a theorem.

### Tests

| # | Case | Expected |
|---|---|---|
| F1.1 | REPEATABLE READ transaction opens, withdrawal commits, transaction re-reads after `max_stale_seconds` | Zero rows |
| F1.2 | Same, re-reads within the bound | Rows still visible. This is the limitation, retained and measured, not hidden |
| F1.3 | READ COMMITTED transaction, withdrawal commits, re-reads immediately | Zero rows. Baseline behaviour, must not regress |
| F1.4 | Fence worker with `fence_action = 'terminate'`: a sleeping stale session is terminated within one poll interval | Session gone, `FENCED` event written |
| F1.5 | A session that began **after** the fence is not actioned | No false positive on fresh sessions |
| F1.6 | Fence worker cannot read governed tables | Permission denied. Proves the worker is outside the data path |
| F1.7 | `max_stale_seconds` set to 0 | Governed tables return zero rows to every session. Degenerate but must fail closed, not open |
| F1.8 | Fence worker crashes mid-run and restarts | Unprocessed fences are reprocessed; actions are idempotent |

### What it costs

- One `clock_timestamp()` and one `transaction_timestamp()` per row evaluation, both cheap, but `clock_timestamp()` is `VOLATILE` so it blocks some planner folding. Measure the read overhead against v1 in E3.
- Long analytical transactions over governed tables stop working beyond the bound. That is the intended behaviour and it is a real usability cost; report it as such. The workaround an operator would reach for, raising the bound for reporting sessions, reopens the window, which is exactly the trade to present.
- One background worker, one poll interval of latency on mechanism 2.

### How it fails

If the worker is down, mechanism 1 still holds, so exposure is bounded by `max_stale_seconds` for new reads but in-flight sessions are not terminated. Health endpoint reports `fenceWorkerLagSeconds`, and a lag beyond one bound is an alert. If the worker is misconfigured to terminate aggressively, the symptom is application errors, not a leak, which is the right direction for the failure to point.

---

## F2. Constraint channel sealing

### What it does

PostgreSQL's documentation states that referential integrity checks, such as unique constraints and foreign keys, always bypass row security. So a row hidden by a consent policy can still be detected through its constraints. An application operating under a purpose that grants it nothing can insert a candidate value and read the outcome: a unique violation means a hidden row holds that value. The same applies to foreign keys, which reveal whether a referenced hidden row exists. F2 finds these channels by analysing the schema, closes the ones that can be closed, routes the ones that cannot through an RLS-aware check, and normalises the error surface so the outcome carries no information.

### The gap it closes

That RI checks bypass row security is documented, well known to PostgreSQL practitioners, and discussed in security advisories. What does not exist is a tool that enumerates the channels for a given schema, closes them, and measures the residual leak. POLICY_COMPILER section 9 currently disposes of this in one sentence: "side channels are out of scope: timing, error messages, and constraint violations can reveal the existence of hidden rows, which is a known research area, not something this project solves." F2 moves that sentence from the limitations into the contributions, for the constraint channel specifically, and leaves timing out of scope.

Novelty: high as an artefact, moderate as an insight. The insight is documented; the sealing compiler and the measured oracle-success rate are not. Position it as engineering-with-measurement, not as a discovery, and cite the PostgreSQL documentation for the underlying behaviour rather than presenting it as a finding.

### Mechanism

A schema analyser reads `pg_constraint`, `pg_index` and `pg_policy` and classifies every constraint touching a governed table.

**Class 1: unique or primary key constraints not prefixed by the enforcement key.** A unique index on `(pan)` over a governed table is an oracle across all principals. Where application semantics permit, it is rescoped to `(lineage_id, pan)`, which makes the oracle answer only about rows the session can already see.

Be careful here, and say so in the report: rescoping changes application semantics. A national identifier that was globally unique becomes unique per lineage, so duplicates across principals become possible. For a column where global uniqueness is a real requirement, rescoping is wrong, and the constraint goes to class 3.

**Class 2: foreign keys from a less-governed table into a governed table, and from a governed table into the consent schema.** The FK reveals existence of the referenced row regardless of policy. The composite `(artefact_id, lineage_id)` key added in FIXES item 1 is in this class: it can reveal whether a given artefact exists. Classify it explicitly rather than leaving it for check 9 to find. Replaced by a `CONSTRAINT TRIGGER`, deferred to commit, that performs the existence check through a path that is subject to RLS, so a reference to a row the session cannot see fails exactly as a reference to a non-existent row does.

**Class 3: constraints that must stay global.** The check is moved into a deferred constraint trigger owned by `adce_constraint`, a role that can see all rows for the purpose of the check only, and whose only capability is to raise or not raise. The trigger body never returns a value and never writes, so what crosses the boundary is one bit, which is unavoidable if the constraint is to mean anything. This is stated as a residual leak of exactly one bit per insert attempt, with a rate limit as the mitigation, not a fix.

**Error normalisation.** Every constraint failure on a governed table is mapped to one error code with one message and no detail, hint or constraint name. Implemented at two layers, because either alone is bypassable: a PostgreSQL error-mapping layer in the trigger functions, and a FastAPI exception handler for anything reaching the API. SQLSTATE is normalised to a single project-specific class so an attacker cannot distinguish unique from FK from check.

Timing is explicitly out of scope and stated as such. Normalising error timing requires constant-time behaviour this project will not attempt, and claiming it would be the kind of overclaim that gets caught.

### Schema and code changes

- `src/adce/seal/analyser.py`: reads catalogs, emits a classification report.
- `src/adce/seal/planner.py`: emits migration SQL for classes 1 and 2, and trigger definitions for class 3.
- Migration generated, not hand-written, but committed, so the schema stays reproducible and reviewable.
- Role `adce_constraint`, owning only the trigger functions.
- `src/adce/api/errors.py`: the normalisation handler.
- New invariant check 9: every unique constraint on a governed table is either lineage-prefixed or registered in `consent.sealed_constraint` with a reason. An unclassified constraint is a build failure.

### Effect on the faithfulness proof

None on the read predicate, which is why F2 is the cheapest feature in the set. The faithfulness property is about which rows the predicate admits; F2 changes which side effects reveal rows it does not admit. Keep them separate in the write-up, because conflating them would be a claim that the proof covers side channels, which it does not.

If class 3 triggers are implemented, add an invariant: no class 3 trigger function returns a row or writes to a table. Check it by inspecting `prosrc` in CI, crude but sufficient, and by a test that asserts the function's return type is `trigger` and that it performs no `INSERT`, `UPDATE` or `DELETE`.

### Tests

| # | Case | Expected |
|---|---|---|
| F2.1 | Oracle attack on a class 1 constraint, v1 schema | Attacker distinguishes hidden-row-exists from not. Recorded as the baseline leak |
| F2.2 | Same attack, v2 sealed schema | Indistinguishable outcomes |
| F2.3 | Oracle attack through a class 2 FK, v1 then v2 | Leaks, then does not |
| F2.4 | Class 3 constraint still enforces global uniqueness | Duplicate across principals is rejected |
| F2.5 | Class 3 oracle | One bit leaks. Asserted, not denied, and the test's name says so |
| F2.6 | Error surface: unique, FK and check violations on governed tables | Identical SQLSTATE, message and absence of detail |
| F2.7 | Analyser on a schema with a deliberately unregistered unique constraint | Build fails |
| F2.8 | Sealed schema passes the full v1 adversarial suite | No regression. Sealing must not open a read path |

### What it costs

- Deferred constraint triggers are slower than native RI checks, and the gap grows with batch size. Measure on the write path in E3b, which v1's E3 does not cover and which has to be added.
- Lineage-prefixed unique indexes are wider, so storage grows. Goes into E4.
- Rescoped constraints change application semantics. This is a correctness cost, not a performance cost, and it is the one a reviewer will press on. Have the class 1 versus class 3 decision written down per constraint, with a reason, before being asked.

### How it fails

A deferred trigger that raises at commit converts a per-statement error into a whole-transaction rollback, which applications handle badly. Document it. If the analyser misclassifies, the symptom is either a build failure (safe) or an unsealed channel (unsafe), so the invariant check is the thing that must not be skipped.

---

## F3. Per-principal crypto-shredding

### What it does

v1 erases governed rows with `DELETE`, which leaves the data in the write-ahead log, in any base backup, and on any replica. PRD section 7 puts erasure from backups out of scope and says so explicitly, which is honest but leaves the project's strongest claim stopping short of the thing the law is actually about. F3 encrypts a designated set of sensitive columns under a per-lineage key, and destroys that key at withdrawal. From the moment the key is gone, ciphertext in the WAL, in backups and on replicas is unreadable, so erasure reaches places `DELETE` cannot.

### The gap it closes

Scope et al. (DEXA 2021) purge backups by encryption; the technique is theirs and must be cited as prior art, not re-presented. Sun, Guggenberger and Shastri (CACM 69(6), 2026) catalogue right-to-be-forgotten anti-patterns, and relying on `DELETE` for erasure is one of them. What is not in the literature is this technique driven by signed consent artefacts, with the key lifecycle bound to artefact state transitions, and with the read-path cost measured inside a consent-enforcement system.

Novelty: low to medium, and the write-up must say so. The contribution is integration and measurement, specifically the cost curve of key-per-principal encryption under RLS, which nobody has published. Overclaiming here is the most likely way to lose credit on this feature.

### Mechanism

- A key hierarchy with two levels. A per-lineage data encryption key (DEK), and a deployment key encryption key (KEK) from the environment, never in the database.
- `consent.lineage_key (lineage_id, wrapped_dek, created_at, destroyed_at)`. The DEK is stored only wrapped under the KEK.
- Designated columns on governed tables hold `pgp_sym_encrypt` output. Designation is explicit in `consent.encrypted_column`, not a guess: one or two genuinely sensitive columns, for example an identifier column on `customer` and a free-text narration on `txn`. Encrypting everything would make the whole evaluation about pgcrypto throughput and would destroy every index.
- Reads go through a `SECURITY INVOKER` function `app.decrypt_col(lineage_id, ciphertext)` that fetches the wrapped DEK, unwraps with the KEK from a session GUC, and decrypts. `SECURITY INVOKER` matters: the function must not be a privilege escalation, and the caller must still be subject to RLS on the row it came from.
- At withdrawal, inside the same transaction that sets status and queues erasure, `UPDATE consent.lineage_key SET wrapped_dek = NULL, destroyed_at = clock_timestamp()`. The row stays as evidence that a key existed and was destroyed.
- Physical `DELETE` of governed rows still happens at the scheduled sweep. F3 does not replace it; it covers what it cannot reach.

### Schema and code changes

New tables `consent.lineage_key` and `consent.encrypted_column`. Column type changes on designated columns from text to bytea, which is a breaking migration and therefore has to land before any seed is generated for the v2 arm. Functions `app.decrypt_col`, `consent.wrap_dek`, `consent.unwrap_dek`. The KEK arrives as a session GUC set from the environment by `src/adce/db/session.py`, which means the application process holds the KEK; say so, because it is the honest limitation, and name the production answer (an external KMS or HSM) without pretending to have implemented it.

### Effect on the faithfulness proof

The read predicate does not change: encryption is orthogonal to row visibility. But a new property enters, and it has to be stated separately because the existing proof says nothing about it: after `destroyed_at` is set, no path returns plaintext for that lineage. Prove it by test, not by SMT, and state that the SMT proof does not cover it. Resist the temptation to fold it in; a proof obligation about key state is a different proof.

### Tests

| # | Case | Expected |
|---|---|---|
| F3.1 | Read a designated column under a valid artefact | Plaintext |
| F3.2 | Withdraw, then read before the erasure sweep | No plaintext. Decryption fails cleanly, not with a crash |
| F3.3 | Recover the row from a WAL segment or base backup taken before withdrawal, then attempt decryption with the key destroyed | Ciphertext only. This is the whole feature, and it is the test to put in the demo |
| F3.4 | `app.decrypt_col` called by a session with no purpose | Zero rows reach the function, so nothing decrypts |
| F3.5 | `app.decrypt_col` is `SECURITY INVOKER` and not in the `SECURITY DEFINER` prohibition's scope | Invariant check 5 still passes |
| F3.6 | Key destruction is idempotent and recorded | Second withdrawal attempt returns 409, `destroyed_at` unchanged |
| F3.7 | Read overhead on designated columns, v1 versus v2 | Measured, reported in E3 |

### What it costs

High, and the honest accounting is part of the feature. pgcrypto symmetric decryption per row on the read path. Designated columns cannot be indexed or filtered usefully, so any query predicate over them becomes a scan plus decrypt. The migration is breaking. The KEK lives in the application process. And a replica or backup restored while the key still exists is still readable, so the guarantee is about the moment of destruction onward, not retroactive.

### How it fails

If the KEK is lost, all data is unreadable, which is a total loss, not a graceful degradation. Say so. If key destruction is not in the withdrawal transaction, there is a window where status is WITHDRAWN but plaintext is still reachable, which is the bug this feature exists to avoid, so it is asserted by F3.2 running immediately after commit.

---

## F4. Multi-Consent-Manager reconciliation

**Status, 2026-11-21: CUT (gate G2). Not built; no branch.** it generalises the enforcement key from one lineage to every artefact of the principal, which rewrites all policies and the F5 auditor predicate, adds `principal_id` to every governed row, changes erasure semantics under rule R3 (withdrawing one artefact no longer erases rows another still covers), and breaks existing multi-lineage tests, with a high risk to the verifier proof and to the Tier 1 and 2 suites near the freeze. What it would require is in README Limitations.

### What it does

The DPDP Rules let a data principal use more than one registered Consent Manager, so a data fiduciary can hold two or more independently signed, independently valid artefacts covering overlapping categories for the same person, with different purpose sets, different validity windows and different data-life values. v1 has no defined answer for this: its predicate is a single existential over one lineage, so whichever lineage a row happens to carry decides, and the other artefacts are invisible to enforcement. F4 defines an algebra over the applicable artefact set, resolves it to a single enforcement decision, and compiles that decision into the predicate.

### The gap it closes

The MeitY/NeGD Business Requirement Document for Consent Management (June 2025) specifies Consent Manager behaviour and the six "Code for Consent" prototypes implement pieces of it, but the multi-issuer resolution problem sits on the fiduciary's side of the interface, which the BRD does not specify. Konstantinidis et al. define consent constraints without an issuer dimension. Account Aggregator and ReBIT define a single artefact's structure, not conflict between artefacts. Policy-combination algebras exist in the access-control literature (XACML combining algorithms are the obvious reference and must be cited), and the contribution here is not a new algebra but the choice of combining rules for consent specifically, with a justification for each rule and an SMT encoding that stays decidable.

Novelty: high, with the caveat that the write-up must position it against XACML combining algorithms rather than presenting rule combination as new.

### Mechanism

The enforcement key generalises from one lineage to the set of artefacts applicable to a row, where applicable means: issued for the row's principal, and covering the row's table category.

Combining rules, each with its reason, because a rule without a reason is arbitrary and will be challenged:

| Rule | Statement | Reason |
|---|---|---|
| R1 Purpose union | A purpose is permitted if any applicable ACTIVE artefact names it | Each artefact is an independent lawful basis. Intersecting them would deny processing the principal actually consented to |
| R2 Retention minimum | A row is within data life only if it is within the data life of **every** applicable ACTIVE artefact | Retention is a limit, not a permission. The most restrictive limit binds, otherwise a second artefact could extend retention the principal never agreed to |
| R3 Withdrawal is lineage-scoped | Withdrawing one artefact removes it from the applicable set and nothing more | A principal withdrawing through one Consent Manager has not spoken for the others. Treating withdrawal as global would be more "privacy-friendly" and would also be wrong, because it destroys a separate valid basis |
| R4 Supersession is issuer-scoped | An artefact may supersede only an artefact from the same `cmId` | Otherwise any registered Consent Manager could capture another's lineage. Already adopted in DECISIONS.md D4 |
| R5 Window intersection per artefact, not across | Each artefact's validity window applies to itself | Intersecting windows across issuers would shrink a basis for no reason |
| R6 Empty applicable set denies | No applicable ACTIVE artefact means zero rows | Fail closed, consistent with the rest of the system |

A conflict ledger records every row-visibility decision where two applicable artefacts disagreed, so the evaluation can report how often resolution actually mattered rather than asserting that it does.

### Schema and code changes

- Governed rows gain `principal_id UUID NOT NULL`, indexed with the table's category on `(principal_id, collected_at)`. `lineage_id` is kept, now as evidence of which artefact authorised collection rather than as the enforcement key.
- `consent.cm_registry` gains nothing structural, but a second simulated Consent Manager with its own key pair enters the seed, which also strengthens the signing tests.
- `consent.resolution_conflict (row_ref, principal_id, category, decided_at, rule, artefacts)` for the ledger.
- `src/adce/compiler/resolution.py` holding R1 to R6, imported by `semantics.py`. One source for compiler and verifier, as before.

### Effect on the faithfulness proof

This is the feature that changes the proof most, and it is the reason it is a stretch rather than core. The predicate becomes an existential paired with a negated existential:

```
EXISTS a1 . applicable(a1) AND active(a1) AND in_window(a1, t)
             AND covers_purpose(a1, p) AND covers_cat(a1, cat)
AND
NOT EXISTS a2 . applicable(a2) AND active(a2)
                AND r_collected + life(a2) <= t
```

Both quantifiers are bounded over artefacts of one principal and category, so the encoding stays in the decidable fragment the project already uses, with one additional uninterpreted function. The `NOT EXISTS` is the R2 minimum expressed without an aggregate, which is deliberate: a `min` over a set would need either a recursive encoding or an array theory, and both would push solver times up and `UNKNOWN` rates with them.

Expect solver time to rise. Report it as part of E5 and report the `UNKNOWN` count honestly. If `UNKNOWN` rises above a few percent, that is a finding about the cost of expressiveness, and it is more interesting than a clean result.

New mutations: M12 drop the `NOT EXISTS` (expect `OVER_PERMISSIVE`, retention breach), M13 use intersection instead of union for purposes (expect `UNDER_PERMISSIVE`), M14 use retention maximum instead of minimum (expect `OVER_PERMISSIVE`).

### Tests

| # | Case | Expected |
|---|---|---|
| F4.1 | Two ACTIVE artefacts from different CMs, purposes {LOAN_ASSESSMENT} and {CROSS_SELL} | Both purposes see rows (R1) |
| F4.2 | Same, data lives 365 and 90, row is 120 days old | Zero rows under both purposes (R2) |
| F4.3 | Withdraw one of two | Rows stay visible under the surviving artefact's purposes only (R3) |
| F4.4 | CM B attempts to supersede CM A's artefact | 422, `CROSS_ISSUER_SUPERSESSION` (R4) |
| F4.5 | Withdraw both | Zero rows, both erasure tasks queued, erasure runs once (R6, idempotence) |
| F4.6 | No applicable artefact for the row's category | Zero rows (R6) |
| F4.7 | Conflict ledger records F4.2 | One entry naming rule R2 and both artefacts |
| F4.8 | The whole v1 adversarial suite with a single artefact per principal | Unchanged results. F4 must generalise, not alter, the single-issuer case |

### What it costs

A wider predicate with two quantifiers instead of one, which means more solver time and a different query plan. The `NOT EXISTS` is the expensive half at query time and needs an index on `(principal_id, status)` over `consent_artefact` plus the data-life column available without a second lookup. Check the plan; if the `NOT EXISTS` becomes an anti-join over a large artefact set, the read overhead will dominate the whole evaluation.

### How it fails

The most likely bug is R2 implemented as a maximum, which leaks retention and is caught by M14. The second most likely is the applicable set computed from `lineage_id` rather than `principal_id`, which silently reduces F4 to v1 behaviour and passes every test except F4.1. Make F4.1 a required test.

---

## F5. Authorisation time travel

### What it does

A compliance officer looking at a query that ran three months ago cannot currently answer "was that authorised at the time?" from the system itself, because the artefact state has moved on. Any answer has to be reconstructed by hand from the audit log. F5 keeps a bitemporal history of artefact state and lets an auditor session declare a point in time, after which the enforcement predicate itself answers the question: the same policy that enforces today evaluates against the state as it was known then.

The attraction is that the answer comes from the enforcement mechanism rather than from a reconstruction of it. A reconstruction can disagree with the mechanism. This cannot.

### The gap it closes

Temporal databases are a mature field and nothing here is new about bitemporality itself, which the write-up must concede early. PostgreSQL 18 and 19 add application-time primitives, `PRIMARY KEY ... WITHOUT OVERLAPS` and `UPDATE ... FOR PORTION OF`, but not system-versioned tables, so system time still has to be maintained by triggers. Cite that accurately: the application-time feature exists, the system-time feature does not.

What does not exist is evaluating an access-control policy as of a past instant to answer whether a recorded access was authorised, inside a consent-enforcement system, with the policy and the historical answer derived from one source. Blockaid (OSDI 2022) verifies access-policy compliance with SMT at request time; Ote (OSDI 2026) extracts policies by concolic execution; neither answers the retrospective question.

Novelty: medium-high. Honest framing: a known technique applied to a question the prior work does not ask, with the guardrail that makes it safe to expose.

### Mechanism

- A history table `consent.consent_artefact_history` with system-time validity `sys_from`, `sys_to`, maintained by a trigger on `consent_artefact`. Current rows have `sys_to = 'infinity'`. The artefact's own `consent_start` and `consent_expiry` remain application time, so the table is genuinely bitemporal and the distinction has to be explained in the report, because it is the part that gets confused.
- A session GUC `app.as_of`. When set, the predicate resolves artefact state from the history table as of that instant instead of from the current table.
- **The guardrail, which is the part that matters.** `app.as_of` is honoured only for role `adce_auditor`. For `adce_app` it is ignored, and attempting to set it is recorded as an `AS_OF_DENIED` event. Without this, time travel is a complete bypass: an application sets `as_of` to a moment before the withdrawal and reads everything. Implement the restriction inside the predicate, by making the as-of branch conditional on `current_user`, not in application code, because application code is not an enforcement point in this architecture.
- `adce_auditor` holds `SELECT` only, on governed and consent tables, and is excluded from write policies entirely.
- An `/v1/audit/replay` endpoint takes a `processing_log` entry and re-evaluates the recorded query shape against the as-of state, returning authorised or not with the artefact that decided it.

### Schema and code changes

- `consent.consent_artefact_history`, plus history tables for `artefact_purpose` and `artefact_category`, since a supersession that narrows purposes changes those and not the artefact row. Missing these is the most likely implementation error, and it would make the replay answer wrong in exactly the case the feature exists for.
- Trigger `consent.fn_artefact_history()` on insert, update and delete of all three.
- Role `adce_auditor`.
- New conjunct kind `as_of_resolution`.
- `src/adce/api/replay.py`.

### Effect on the faithfulness proof

`t` is already universally quantified in the SMT encoding, so evaluating at a past `t` needs no new machinery, which is the pleasing part. What does need stating is a second property: for every `t`, the history table's state as of `t` equals the state the current table held at `t`. That is a property of the trigger, not of the predicate, and it is proven by test, not by SMT. Keep the two claims separate.

Add mutation M15: honour `as_of` for `adce_app`, expect `OVER_PERMISSIVE`. This is the mutation that proves the guardrail is in the enforcement path rather than in the API.

### Tests

| # | Case | Expected |
|---|---|---|
| F5.1 | Auditor sets `as_of` before a withdrawal | Rows visible as they were |
| F5.2 | `adce_app` sets `as_of` before a withdrawal | `as_of` ignored, zero rows, `AS_OF_DENIED` recorded. The important test |
| F5.3 | Auditor sets `as_of` inside a supersession that narrowed purposes | Rows visible under the then-current purpose set, not the current one. Requires the purpose history table |
| F5.4 | Auditor attempts any write | Permission denied |
| F5.5 | `as_of` in the future | Rejected, not clamped to now |
| F5.6 | Replay a `processing_log` entry whose query was authorised, and one whose purpose was later removed | Correct verdict both ways |
| F5.7 | History completeness: for 200 random instants, reconstructed state equals a state recorded independently by the test harness at the time | Exact match. This is the trigger-correctness proof |
| F5.8 | `as_of` unset | Current behaviour, bit-identical to v1 results |

### What it costs

Write amplification on artefact state changes, since every change writes a history row across three tables. Storage grows with artefact churn, which goes into E4 and which the withdrawal-heavy arms of E2 will make visible. The as-of branch in the predicate adds a conditional, which may cost a plan the planner would otherwise have chosen; check `EXPLAIN` with `as_of` unset and confirm the plan matches v1's, because a regression on the common path to support a rare one would be a bad trade.

### How it fails

The dangerous failure is the guardrail implemented in application code, where a direct database connection bypasses it. F5.2 exists to catch it and must run as a real connection, not through the API. The quiet failure is incomplete history on the purpose and category tables, which gives confidently wrong replay answers, and F5.7 is what catches that.

---

## 6. What to say about all five, and what not to say

Say:

- These are five properties the baseline cannot provide, each measured on its own axis against the baseline.
- Three of the five (F1, F4, F5) change the semantics the compiler and verifier are built from, so the faithfulness contribution extends to cover them, and five new mutations test that extension.
- Each feature has a stated cost and at least one stated residual limitation.

Do not say:

- That bounded staleness, crypto-shredding, bitemporal history or policy combination are new. They are not, and the prior work to cite for each is named in its section.
- That the SMT proof covers side channels (F2), key state (F3) or trigger correctness (F5). It covers the read predicate against the stated semantics, and the write-up should say so in those words in three places.
- That v2 is better than v1. Report what each property cost.
