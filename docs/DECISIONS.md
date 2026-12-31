# Decision record

Status: settled. These are binding on every later document and on the code. Each entry lists the options that were open, the one chosen, and the reason. If a decision is reversed, the entry is amended in place with a dated note, never deleted, because the compiler, the verifier and the published measurements all depend on which option is in force.

Date settled: 2026-11-01.

---

## D1. Who deletes governed rows (blocks M2 and M4)

### The problem

`adce_app` holds `DELETE` but there is no `DELETE` policy, so deletes silently affect zero rows. `adce_owner` is subject to forced RLS and also has no policy. So as the specification stands, nothing in the system can physically erase a withdrawn row, which makes FR4.3 unimplementable. The same gap blocks per-row data-life expiry, which has no requester at all.

### Options

| Option | Mechanism | Consequence |
|---|---|---|
| A | Dedicated non-owner role `adce_lifecycle` with its own `DELETE` policy on each governed table | Deletion is itself policy-filtered, so "can it delete an ACTIVE artefact's rows" becomes a testable property. No invariant is weakened. Costs one more role, one more policy per table, and the policy has to be compiled and verified like the others |
| B | `SECURITY DEFINER` function owned by a role with `BYPASSRLS` | Smallest code change. Directly contradicts TESTING B5 and invariant check 5, which forbid `SECURITY DEFINER` over governed tables. Would require narrowing an invariant that exists to catch exactly this pattern |
| C | Superuser worker | Simplest to write. A superuser ignores forced RLS entirely, so the erasure path would have no enforceable limit at all, and attack C1 (superuser bypass) would stop being a documented limitation and become a design dependency |

### Chosen: A

Option A is the only one where the deleting identity is still inside the enforcement model. That matters for the project's argument, not just its tidiness: the claim is that the database is the single enforcement point, and an erasure path that bypasses the database's own policies contradicts it. B and C both make the strongest sentence in the report false.

### What this requires

1. Migration adds role `adce_lifecycle`: `NOLOGIN` is wrong here because pg_cron needs to connect, so `LOGIN`, no superuser, no `BYPASSRLS`, owns nothing.
2. Grants: `SELECT, DELETE` on governed tables, `SELECT` on consent tables, `SELECT, UPDATE` on `consent.erasure_task`, `INSERT` on `consent.consent_event`, `INSERT, UPDATE` on `consent.processing_log`. No `INSERT` or `UPDATE` on governed tables.
3. A `DELETE` policy per governed table, named `<table>_lifecycle_delete`, whose `USING` clause admits a row only when the row's lineage has **no** ACTIVE artefact covering it, or the row is past the data life of every applicable artefact. Written as the negation of the read predicate, derived from the same `semantics.py`, not hand-written.
4. The pg_cron job runs as `adce_lifecycle`.
5. Test (TESTING group D, new case D9): with an ACTIVE in-window artefact, `adce_lifecycle` attempting `DELETE FROM app.txn WHERE lineage_id = <active>` affects zero rows. This is the test that answers "what stops it deleting live data".

**Amended 2026-11-01**, while landing FIXES item 3. PostgreSQL applies SELECT policies when a DELETE's WHERE clause reads a column, so a DELETE-only policy cannot target anything: with only `<table>_lifecycle_delete`, `DELETE ... WHERE lineage_id = <withdrawn>` removed 0 of 51 rows. Two changes, both binding:

1. **A SELECT policy for `adce_lifecycle`**, `<table>_lifecycle_select`, with the same `USING` as the DELETE policy: the erasable predicate, generated from `semantics.py`. Without it D9's zero-rows half would pass for the wrong reason and its erasure half would fail.
2. **Column-scoped SELECT.** `adce_lifecycle` holds `SELECT` only on each governed table's primary key, `lineage_id` and `collected_at`, which is all a targeted DELETE reads, and on no personal-data column. Even a wrong SELECT policy then exposes no personal data: with the SELECT policy replaced by `USING (true)`, the role still could not read a single personal-data column. The guarantee is that the erasure role cannot see personal data at all, not merely that it sees only erasable data.

### The related gap this closes

The documents never said where an inserting application gets the `artefact_id` it must tag a row with. Settled here: the application supplies it explicitly, and an `INSERT` policy's `WITH CHECK` requires that the referenced artefact is ACTIVE, in window, covers the session's declared purpose, and covers the table's category. An application therefore cannot tag a row to an artefact that does not authorise the purpose it is currently operating under. See FIXES.md item 2 for the policy text.

**Amended 2026-11-01**, after FIXES item 2 landed. Item 2 made the `WITH CHECK` identical to the read predicate, which is keyed on lineage, so it did not constrain the evidence tag: `adce_app` could insert a row naming a superseded artefact of an active lineage, and an `UPDATE` could move a row's tags to another visible lineage or move `collected_at` forward past the data-life boundary. Two additions, both binding:

1. **Create predicate.** `INSERT` is held to `authorises_create`, which is the read predicate and also `r.artefact_id` = the lineage's ACTIVE artefact. Insert only: older rows legitimately name superseded artefacts. M6 therefore proves two faithfulness properties, read and create (POLICY_COMPILER section 1), with mutations M16 and M17 distinguishing them.
2. **Frozen columns.** `adce_app` holds column-level `UPDATE` on every governed column except `artefact_id`, `lineage_id` and `collected_at` (migration 009, invariant check 12). Moving `collected_at` forward would revive rows past their data life with the `WITH CHECK` passing, which defeats FR4.4.

**Amended 2026-11-01**, after migration 015 bounded `collected_at`. The bound left the value the application's choice on `INSERT`: a row inserted with a `collected_at` in the future stays inside its data life for as long as the application likes. `adce_app` now holds column-level `INSERT` on every governed column except `collected_at` (migration 018, invariant check 12), so the column default always applies and `collected_at` is the time of the inserting transaction. Revoking the column was chosen over a trigger comparing it with `clock_timestamp()`, which would bound the value and still let the application choose it. Two consequences, both binding:

1. The seed writes aged data as the bootstrap superuser, as it always has, so the data-life fixtures and E3 are unaffected.
2. **A production loader importing historical data needs a role of its own,** holding `INSERT` on `collected_at` with a bounded check on the value (no later than the time of loading, and inside the range migration 015 enforces). None exists. `adce_app` must not become that role: granting it the column back reopens the surface this amendment closes.

---

## D2. Category model (blocks M6)

### The problem

POLICY_COMPILER condition 6 says "the category of `r`'s table is in the category set of `a`", and calls it "static per table, resolved at compile time". No mapping from table to category exists anywhere, so the installed policies omit condition 6 entirely and are more permissive than the specification. The tests do not catch it because every seeded artefact covers all four categories.

### Options

| Option | Granularity | Consequence |
|---|---|---|
| A | Table-level: one category per governed table, in a registry table | Matches the seed (four categories, four governed tables). Condition 6 stays a single conjunct. Cannot express "consent covers phone but not name" within one table |
| B | Row-level: a `category` column on each governed row | Expresses partial coverage within a table. Changes the IR, adds a column to every governed table, and makes the category a value an inserting application chooses, which needs its own `WITH CHECK` guard |
| C | Column-level: category per column, enforced by column-level privileges plus RLS | Closest to how data categories are actually written in consent notices. Column privileges are not row-scoped, so it needs a second enforcement mechanism alongside RLS, and the faithfulness proof would have to cover both |

### Chosen: A

The reference scenario in PRD section 9 is one category over one table. No test, attack or evaluation in the specification needs sub-table granularity, and B and C both enlarge the IR, which enlarges the SMT encoding, which is where the contribution lives. Buying expressiveness the evaluation never exercises costs solver time and `UNKNOWN` outcomes for nothing.

Recorded as a limitation in the report, in these words: enforcement granularity is the table, so a consent artefact covering some but not all attributes of a category is approximated by the whole table. C is named as the natural extension.

### What this requires

1. New table `consent.table_category (schema_name, table_name, category_code, PRIMARY KEY (schema_name, table_name))`, seeded by migration, referencing `consent.data_category(category_code)`.
2. Seeded mapping, confirmed against the repository's actual table and column names:

   | Table | Category |
   |---|---|
   | `app.customer` | `CONTACT_DETAILS` |
   | `app.account` | `ACCOUNT_DETAILS` |
   | `app.txn` | `BANK_TRANSACTIONS` |
   | `app.loan_application` | `LOAN_DETAILS` |

   The mapping must be total over governed tables, and new invariant check 8 enforces that.

   Open question to record in the limitations rather than resolve now: `app.loan_application` may be the fiduciary's own processing record rather than the principal's data obtained under consent, and those are different lawful bases. It stays governed for this project because it holds data the principal submitted. State in the report that the governed set was taken as the whole application schema, and that a production deployment would govern only data held under consent.
3. Invariant check 8 (new): every table with forced RLS in schema `app` has a row in `consent.table_category`. A governed table with no category is a build failure, not a default-allow.
4. Condition 6 is **not** compiled away. The table's category is static, but the artefact's category set is not, so `to_sql()` emits an `EXISTS` over `consent.artefact_category` and `to_smt()` emits `covers_cat(a, <literal>)`. The POLICY_COMPILER sentence "resolved at compile time" is wrong as written and is corrected in FIXES.md item 5.
5. Test fixtures must include at least one artefact whose category set omits a governed table's category, or the conjunct is untested. Fixture state F6 (new) covers this, and the category it omits is `LOAN_DETAILS`, since PRD section 9's reference scenario consents to `BANK_TRANSACTIONS` only and that is the omission a reviewer would construct.

---

## D3. Signing specification (blocks M2)

### The problem

API.md says the signature covers "the canonical serialisation of `signedFields` in the listed order" and defines neither the canonicalisation nor a rule for fields outside the list. Three concrete attacks follow. First, a withdrawal is described as "the same envelope" plus `action` and `targetArtefactId`, and neither appears in the example `signedFields`, so a validly signed consent artefact can be replayed as a withdrawal of an arbitrary artefact. Second, `alg` travels inside the document, so the document chooses its own verification algorithm. Third, with the field list inside the document, an attacker who can reorder or shorten the list changes what the signature means.

### Options

| Option | Mechanism | Consequence |
|---|---|---|
| A | RFC 8785 JSON Canonicalization Scheme over the whole document with the `signature` member removed | Every field is covered by construction, so there is no list to attack and no unsigned-field rule to get wrong. Needs a JCS implementation, which is small and testable against the RFC's own vectors |
| B | Keep `signedFields` but pin the canonicalisation and reject any member not in the list | Keeps the current document shape. The server must now enforce a whitelist, and every format extension has to update both the list and the whitelist. Two places to get wrong |
| C | JWS with detached payload (RFC 7515 plus RFC 7797) | Standard, well-reviewed, off-the-shelf libraries. Changes the wire format away from the Account Aggregator shape the reference format is modelled on, and the protected header still has to be constrained to defeat algorithm confusion |

### Chosen: A, with three additions

A removes a whole class of bug rather than specifying it carefully. The additions close the remaining two attacks.

1. **Canonicalisation.** RFC 8785 JCS over the document with the `signature` member removed. Timestamps are RFC 3339, UTC, suffix `Z`, second precision, no fractional part. Absent means absent: an explicit `null` for any member is a `SCHEMA_INVALID` rejection, so the same logical document has exactly one encoding. JCS already fixes key ordering, string escaping and number formatting.
2. **Algorithm comes from the registry, never the document.** `consent_manager` gains a `sig_alg` column. The server verifies with the algorithm registered for `cmId`. A document carrying `signature.alg` is rejected with `SCHEMA_INVALID` rather than ignored, so a probe is visible in the logs instead of silently tolerated.
3. **Document type inside the signed body, plus domain separation.** Every document carries `docType`, one of `CONSENT_ARTEFACT` or `CONSENT_WITHDRAWAL`, and the signing input is `"adce-v1:" || docType || ":" || <JCS bytes>`. A consent artefact's signature is therefore not a valid signature over any withdrawal, whatever fields it contains. `targetArtefactId` is a required member when `docType` is `CONSENT_WITHDRAWAL`, and being inside the document it is covered.

`signature` keeps only `value`. `signedFields` is removed from the format.

Full specification, including the exact rejection order and test vectors to generate, is in SIGNING.md.

### Why this is not optional

Once fixtures are signed, the serialisation cannot change without invalidating them, so this has to be fixed before the seed is rebuilt through ingestion. It also has to be fixed before group F attacks are written, since F1, F2, F3 and F6 all assert on this behaviour.

---

## D4. Supersession (blocks M2, changes the IR)

### The problem

This is a genuine contradiction in the specification, not an omission. Condition 1 ties a row to one `artefact_id`. Condition 2 requires that artefact to be ACTIVE. So superseding an artefact immediately hides every row tagged with it, under every purpose. But test D7 expects that when a new artefact narrows the purpose set, rows stay visible under the purposes that survived. As written, supersession can only hide rows. It can never narrow or broaden access, which is the only reason supersession exists.

### Options

| Option | Mechanism | Consequence |
|---|---|---|
| A | Re-tag rows at supersession: `UPDATE` governed rows to point at the new artefact | Keeps the predicate as it is. Requires a mass `UPDATE` over governed rows inside the supersession transaction, which takes row locks across the principal's data and lands directly in the withdrawal-latency measurement. Also makes the row tag no longer evidence of what authorised collection |
| B | Recursive predicate following the `supersedes` chain | No write amplification. The chain has unbounded depth, so the SQL needs a recursive CTE inside a policy evaluated per row, and the SMT encoding needs either unbounded recursion or an arbitrary depth bound. The proof then holds only up to that bound, which weakens the headline result |
| C | Lineage key: every artefact in a supersession chain shares an immutable `lineage_id` (the root artefact's id); governed rows are tagged with `lineage_id` for enforcement and keep `artefact_id` as evidence | Row tags never change. The predicate stays a single existential over one artefact. At most one ACTIVE artefact per lineage is a database invariant, so the existential is effectively a lookup. Costs one column on each governed table and one partial unique index |

### Chosen: C

C is the only option that is both correct and expressible. B fails the thing the project is being graded on: a bounded-depth proof is a decorative proof, and POLICY_COMPILER section 9 already commits to reporting limits honestly, so a depth bound would have to be declared and would invite exactly the question you do not want. A is correct but pollutes the measurement that is the project's second contribution, which is a bad trade for a column.

`lineage_id` is immutable precisely because it is the root's id, fixed when the row is inserted, so tagging the row with it introduces no update path.

### What this requires

1. `consent_artefact` gains `lineage_id UUID NOT NULL`. For a root artefact, `lineage_id = artefact_id`. For a superseding artefact, `lineage_id` is inherited from the artefact named in `supersedes`.
2. Partial unique index: `CREATE UNIQUE INDEX ON consent.consent_artefact (lineage_id) WHERE status = 'ACTIVE'`. At most one ACTIVE artefact per lineage.
3. Every governed table gains `lineage_id UUID NOT NULL`, plus an index on `(lineage_id, collected_at)`. The existing `(artefact_id, collected_at)` index is kept for the evidence join but is no longer on the enforcement path.
4. `semantics.py` condition 1 changes from `r.artefact_id = a.artefact_id` to `r.lineage_id = a.lineage_id`.
5. The SMT encoding adds the at-most-one-ACTIVE invariant as an assumption, matching the index. Without it the solver may produce counterexamples the database cannot contain, which show up as spurious `OVER_PERMISSIVE` findings.
6. A cross-issuer supersession is rejected: an artefact may only supersede an artefact from the same `cmId`. Without that rule any registered Consent Manager could capture another's lineage. New group F attack F8.
7. Test D7 now has a defined expected result: after supersession narrows purposes from {LOAN_ASSESSMENT, CROSS_SELL} to {LOAN_ASSESSMENT}, rows stay visible under LOAN_ASSESSMENT and vanish under CROSS_SELL, with no row updates in between. Assert the absence of the update by checking `xmin` is unchanged on a sample row.

Note that D4 and feature F4 interact. F4 generalises the enforcement key from one lineage to the set of artefacts applicable to a principal and category. C is the right base either way, and FEATURES_V2.md section F4 states the migration path.

---

## D5. What "erased" means, and the M0 log (blocks M4 wording and the report)

### The problem

FR4.5 says a minimal processing record is retained that "does not identify the principal". After erasure the following still exist by design: `data_principal.cm_handle`, the `consent_artefact` row, every `consent_event` for it, and the raw document in MongoDB. The raw document contains the principal's handle and often more. Separately, `processing_log.query_fingerprint` can carry predicate literals, which can be identifying on their own.

### Options

| Option | Mechanism | Consequence |
|---|---|---|
| A | Erase governed rows only; declare retained consent evidence exempt and say so in the limitations | Honest, cheap, and defensible: the evidence is what the audit chain is about, and deleting it would break the chain, which is itself the argument for retaining it. Leaves a plaintext handle in the database after erasure |
| B | A, plus replace `cm_handle` with a peppered hash at erasure and redact `query_fingerprint` to a literal-free digest | Removes the plaintext identifier and the predicate leak. The hash is still a stable pseudonym, so linkage across records survives, which has to be stated rather than glossed |
| C | Crypto-shredding: per-principal keys destroyed at withdrawal, so erasure reaches WAL, backups and replicas | The strongest answer and the honest one for the backup limitation. Schema-invasive and costly on the read path. This is feature F3, not a decision about M0 |

### Chosen: B

A leaves a plaintext identifier sitting in a table after the system has claimed erasure, which a panel will find in about one minute. C is a feature with its own cost curve and belongs in v2, not in the baseline's definition of done.

### What this requires

1. At erasure, `data_principal.cm_handle` is replaced with `'erased:' || encode(hmac(cm_handle, :pepper, 'sha256'), 'hex')`. The pepper comes from the environment and is never stored in the database, so the mapping is not reversible from a database dump alone.
   **Planned for M4, settled 2026-11-01**, so the widening is decided rather than discovered:
   - **Privilege.** `adce_lifecycle` has no access to `data_principal` today (migration 012). The rewrite is an `UPDATE` whose `SET` expression reads `cm_handle`, and that requires `SELECT` on the column it reads, so M4 grants `adce_lifecycle` `SELECT` and `UPDATE` on `data_principal.cm_handle` only, column-scoped, and nothing else on that table. Invariant tests pin the role's consent access to an explicit list; M4 extends the list by exactly that column.
   - **Pepper source.** A session setting, `SET LOCAL adce.pepper = '<value>'`, issued by the worker inside the erasure transaction from its environment, and read in the rewrite with `current_setting('adce.pepper')`. Never stored in a table, never a database default, never in a migration. The same shape as F3's key handling.
   - **The honest limitation.** The worker process holds the pepper. Anyone who can read that process's environment, or a superuser who can watch its session, can compute the mapping. The value also travels in the text of a `SET LOCAL` statement, so `log_statement` must stay `none` (as `docker-compose.yml` sets it): statement logging at `ddl` or `all` would write the pepper into the server log.
   **Amended 2026-11-21 (gate decision G2-15).** The privilege plan above is too narrow to work: an `UPDATE ... WHERE principal_id = ...` must read `principal_id`, and PostgreSQL requires SELECT on every column a WHERE clause reads. `adce_lifecycle` therefore gets `SELECT (principal_id, cm_handle)` and `UPDATE (cm_handle)` on `consent.data_principal`, column-scoped, and nothing else on that table; `principal_id` is an internal key, not personal data. The worker learns which principal from the erasure task itself: `adce_ingest` writes the principal's id into the `erasure_task` row at withdrawal, so the worker needs no new read on `consent_artefact`. A test shows the update works with exactly these columns, and an invariant check pins the column list.
   **Verified 2026-11-21: pg_cron runs jobs as `adce_lifecycle`.** A probe job scheduled by `adce_lifecycle` (`SELECT count(*) FROM app.txn`, every minute) ran six times between 00:10 and 00:15 UTC, each `succeeded` with `username = adce_lifecycle` in `cron.job_run_details`, and was then unscheduled. The expiry and data-life sweeps may therefore run on pg_cron. The erasure worker stays a Python process, because it holds the pepper, which must never reach the database.
2. `processing_log.query_fingerprint` stores a hash of the normalised query shape with all literals stripped before hashing, not the query text.
   **Erasure records, settled 2026-11-01.** The minimal record retained after erasure identifies what was erased by a digest over identifiers only, `hmac(table || primary key || lineage_id, :pepper, 'sha256')`, never over row contents. Two reasons. Contents would force `adce_lifecycle`'s column-scoped SELECT (D1) to widen to the personal-data columns, losing the guarantee that the erasure role cannot see personal data. And nothing in the report needs contents: the record shows that processing happened and that erasure occurred, which needs identity, not values. The digest is peppered rather than a plain hash because artefact rows are retained (point 3), so an unpeppered digest of a `lineage_id` could be reversed by hashing every retained artefact id, which would be a linkage to the principal reversible without the pepper.
3. The raw MongoDB document is retained unchanged. This is deliberate and is the single clearest statement of the tension: the Act requires both erasure of personal data and retention of records of processing, and consent evidence is the record. Say that in the limitations rather than pretending it resolves.
4. FR4.5 is reworded. "Does not identify the principal" becomes: contains no plaintext identifier, and no linkage to the principal that is reversible without the deployment pepper. FIXES.md item 10.

### M0 log and decision rule

Log location: `docs/history/M0_GAP_LOG.md`, one dated entry per paper or source, each ending in one sentence on what ADCE adds that the source does not. Decision rule, fixed in advance so the finding does not get argued with afterwards: an adverse finding on contribution 1 (policy generation with machine-checked faithfulness) rescopes contribution 1 to the verification half and promotes the withdrawal-path measurement to the headline. It does not pause the build, because contribution 2 and the whole v1-versus-v2 comparison survive intact. An adverse finding on contribution 2 does pause the build, because nothing else carries the project.

---

## D6. The cache comparison arm

### The problem

CLAUDE.md invariant and ARCHITECTURE section 4 both forbid caching anywhere in the decision path, and give withdrawal immediacy as the reason. EVALUATION E2 includes a TTL-cache arm. A cache that exists behind a flag in the enforcement code is a cache in the enforcement code, and the invariant becomes a comment.

### Options

| Option | Mechanism | Consequence |
|---|---|---|
| A | Drop the arm | The invariant is clean. Loses the comparison against caching approaches such as Sieve, which is the clearest way to show what immediacy costs and buys |
| B | External trace simulator: the bench harness records the event trace, and a standalone program replays it under a configurable TTL, reporting what a cache would have returned | Keeps the comparison and the invariant. Every figure has to be labelled a simulation, and a reviewer may discount it for that reason, which is correct and should be accepted rather than hidden |
| C | Real cache behind a feature flag | Most convincing numbers. Puts a cache in `src/adce/`, so invariant check 1 has to be narrowed and the project's central claim acquires an asterisk |

### Chosen: B

The comparison is worth keeping and the invariant is worth more. B is also the cheaper option: it is one script over a trace file, not a cache with invalidation semantics that would itself need testing.

### What this requires

1. `bench/sim/cache_sim.py` reads `bench/results/<timestamp>/events.jsonl` and emits stale-read counts and durations per TTL value. Nothing under `src/adce/` imports it, and CI asserts that.
2. Every plot and table from it carries the word "simulated" in the caption and the axis label, not only in a footnote.
3. EVALUATION E2 is reworded to describe a simulated arm. FIXES.md item 9. *(Corrected 2026-11-20: this said item 11, which is the invariant check 2 item.)* Done 2026-11-20.

---

## D7. Which time function the predicate uses

### The problem

The predicate uses `now()`, which in PostgreSQL is `transaction_timestamp()`. Inside a long transaction, expiry is evaluated against a clock frozen at BEGIN, so an artefact can expire mid-transaction and the predicate will not notice. That affects test D3 and experiment E2.

### Options

A: `now()` / `transaction_timestamp()`. B: `clock_timestamp()`. C: a stable per-statement wrapper.

### Chosen: B, `clock_timestamp()`

Expiry is a wall-clock property of the artefact, not a property of the reader's transaction, so freezing it is simply wrong. `clock_timestamp()` is `VOLATILE`, which means the planner will not fold it, and the cost of evaluating it per row is small next to the `EXISTS` lookup it sits beside. C buys per-statement stability nobody asked for.

`semantics.py` defines `t := clock_timestamp()` in one place. In the SMT encoding `t` stays universally quantified, so the choice does not change the proof, only what the installed SQL reads.

**Implemented 2026-11-01 (FIXES.md item 6).** Test D3 opens one `adce_app` transaction, reads a lineage, waits past its artefact's expiry, and reads again: zero rows. With `now()` the second read still returned every row. `EXPLAIN (ANALYZE)` of a full `app.txn` read under a purpose, before and after the change, on the same freshly vacuumed data: the same plan, node for node, including the index-only scan on `consent_artefact_one_active_per_lineage` with zero heap fetches and the same loop counts, with `clock_timestamp()` appearing unfolded in that node's filter. No timing is claimed here; measurements come from `make bench`.

### State this plainly in the report, under D7

Switching to `clock_timestamp()` does **not** fix D2. D2 is MVCC snapshot isolation: a REPEATABLE READ transaction whose snapshot predates the withdrawal keeps seeing the withdrawn rows regardless of which clock the predicate reads, because the predicate's lookup of `consent_artefact` is itself served from that old snapshot. The two problems look similar and are unrelated. D2 is what feature F1 addresses, and it is the single most honest limitation in the baseline.

---

### S1 experiment on this decision, 2026-11-21 (D7 unchanged)

Option C (a stable per-statement time) was tried in an experiment, not adopted: with `statement_timestamp()` in every policy the plan is unchanged on both seeds (the consent lookup still runs once per row read), the verifier calls all 28 clauses OVER_PERMISSIVE against the specification, and the installer refuses it. Adoption would change what the specification says (expiry judged once per statement instead of at each row) and needs the verifier to model a statement instant. Evidence: `bench/evidence/2026-11-21_s1-statement-clock/`. Gate G2, 2026-11-21: not adopted; D7 stands.

---

## D8. Policies are installed by code, not by migrations

Added 2026-11-01, after FIXES item 1 landed. Raised during implementation, not in the original documents.

### The problem

"Derive, do not duplicate" cannot be met in append-only SQL migrations. Every fix that touches the predicate would add another complete copy of it, and within three items the repository would hold five versions of the thing the project claims to prove correct.

### Options

| Option | Mechanism | Consequence |
|---|---|---|
| A | Policies rendered from `semantics.py` and installed by `install.py`, which `make migrate` runs after the migrations | One source of truth, and drift becomes testable. The schema is no longer fully described by SQL files, so reproducing it needs the Python code at the right commit, which is already true of the compiler |
| B | Policies in migrations, with the predicate duplicated per migration | Schema fully described by SQL. Defeats the single-source rule that the faithfulness contribution depends on |
| C | Migrations generated from `semantics.py` and committed | Single source and SQL-described schema. The generated file can drift from the generator between commits, so it needs the same drift test as A plus a generation step, for no additional guarantee |

### Chosen: A

With four conditions, each of which exists because A's weakness is that the installed object is produced by code rather than reviewed as text.

1. **From M6, `install.py` refuses to install an unverified policy.** It must render, verify, re-parse per POLICY_COMPILER section 8 step 4, and only then install. The drift test is not the round-trip check: drift compares installed SQL against rendered SQL, while the round trip re-parses installed SQL into IR and compares against the *verified* IR. Add the refusal now as a hard failure on the unimplemented path, with one documented bypass flag that CI asserts is never set outside pre-M6 tests.
2. **`/v1/health` keeps reporting the hand-written policies as unverified** until M6 actually verifies them. If rendering from `semantics.py` makes that counter read zero, M6's "done when" condition stops being observable.
3. **The single-source test's allowlist holds exactly one entry,** migration 005, with a comment saying why and that no second entry is ever added. The migration runner's immutability check already protects that file's contents.
4. **Policy installation is not an online operation.** `DROP POLICY` plus `CREATE POLICY` takes `ACCESS EXCLUSIVE` on each table. Record this in ARCHITECTURE section 4, because it is the same objection POLICY_COMPILER section 4 raises against issuing DDL per artefact arrival.

### Related: the composite foreign key

Also added during item 1 and not asked for by FIXES: a governed row's `(artefact_id, lineage_id)` must match an artefact row, so the evidence tag and the enforcement tag cannot disagree. Approved, with two requirements.

- **`ON DELETE NO ACTION`, explicit, never `CASCADE`.** A cascade would delete governed rows whenever an artefact row went, which is a silent erasure path outside `adce_lifecycle` and outside every policy. D5 keeps artefact rows permanently, so `NO ACTION` blocks nothing in practice.
- **It is a constraint channel and must be registered for F2.** Referential integrity checks bypass row security, so this FK can reveal the existence of a hidden artefact. It goes in `consent.sealed_constraint` with a reason when F2 lands, or invariant check 9 fails the build.

### Related: the one edit to an applied migration

2026-11-01: migration 007 was edited after being pushed, replacing its refusal of non-empty governed tables with un-force, backfill and re-force inside its own transaction, keeping the refusal as a fallback if the backfill reaches nothing. A later migration could not do this, because 007 runs, and refuses, before any later migration is reached. This is the single documented exception to append-only migrations in CLAUDE.md. Databases that applied the earlier 007 need `make reset`.

### Related: assumptions without a solver

`semantics.ASSUMPTIONS` records the at-most-one-ACTIVE-per-lineage invariant with the index that enforces it, and a test checks the index exists. Correct for now, since no SMT encoder exists yet. At M6 this acquires the symmetry POLICY_COMPILER section 3 already applies to conjuncts: **an entry in `ASSUMPTIONS` with no SMT encoder is a build failure**, exactly as a conjunct kind with only one renderer is.

---

## Gate decisions, 2026-11-20

Recorded at the start of the completion plan (gates G1, G3 and the first G2 list). Each is binding on later documents and code in the same way as D1 to D8.

### G1. Schedule and scope

- Hard deadline 2026-12-04. Feature freeze 2026-12-01: after it, only fixes, documentation, demo work and the final tag.
- Work runs in three tiers, in order, none skipped. Tier 1: documentation brought in line with the code, M6 verifier, M2 ingestion with M4 lifecycle, the E2 and E3 harness, the demo. Tier 2: the rest of M3, M5 with the compile queue, the remaining experiments. Tier 3: features F1, F2, F5, F3, F4, in that order.
- Tier 3 is pre-authorised to be cut for time at the freeze: a feature not fully tested and merged by then is reported as designed, not built. Cutting any Tier 1 or Tier 2 item needs an explicit decision.
- Tags: `v1-baseline` (main at `7a0caa7`, the reference for comparisons), then `v1.0-must`, `v1.0-doable`, `v1.0-all` at the end of each tier.

### G2-1. Withdrawal endpoint

`POST /v1/artefacts/{artefactId}/withdraw`, as API.md section 2 specifies. The signed body's `targetArtefactId` must equal the path's `artefactId`; a mismatch is `SCHEMA_INVALID`, 422, with no new error code, and is a group F attack test.

### G2-2. Mutations deferred to Tier 3

M1 to M10, M16, M17 and artefact mutations A1 to A6 are implemented with the verifier (M6). M11 to M15 test features F1, F4 and F5, so they cannot exist before those features: they appear in the mutation table as "deferred to Tier 3", never omitted, and each is implemented when its feature lands. Reports state "17 compiler mutations plus 6 artefact mutations, of which N implemented", with N given.

### G2-3. Where the erasure pepper lives

The erasure worker is a Python process connecting as `adce_lifecycle`. It issues `SET LOCAL adce.pepper` from its own environment inside the erasure transaction, as D5 specifies, and everything that touches the pepper (handle pseudonymisation, erasure-record digests) runs there. The expiry and data-life sweeps run as pg_cron jobs only if a pg_cron job is shown to run as `adce_lifecycle` with its narrow privileges; otherwise they run from the same worker on a timer. D5 is amended with whichever is verified.

### G2-4. Erasure order over an unclosed foreign-key graph

The figures for uncovered parents with covered children are re-measured against the current seed with a saved query, and only measured figures are recorded. The erasure-order test builds its own unclosed graph (an uncovered parent with covered children) as a test fixture rather than depending on the seed.

### G2-5. Experiment numbering

EVALUATION.md's numbering is used. Tier 1 builds E2 (the withdrawal path) and E3 (read-path overhead), and E1 (the correctness matrix) if it can be generated cheaply from the test results; otherwise E1 moves to Tier 2 with E4 and E5.

### G2-6. Negative controls

The demonstration's negative controls are seven: category, clock, quoting, prefix, jcs, lifecycle and lineage. The `set_config` toggle is a scripted demonstration step, not a control.

### G2-7. The demonstration branch

`demo/presentation` is merged into `main` as its own commit, with CI green, so that `main` is the single final artefact. The rule that made the branch safe stays: demonstration code lives only under `demo/` and never edits `src/`, `migrations/` or `tests/`. The branch and the tag `demo-2026-11-02` are kept unchanged.

### G3. Tooling

Installed locally, in project scope and excluded from git: the `frontend-design` skill (`anthropics/skills`, Apache-2.0), copied with `gh` rather than a third-party installer; and the `web-design-guidelines` skill (`vercel-labs/agent-skills`), with its rules pinned to `vercel-labs/web-interface-guidelines` commit `434b7f91364665f2f733b310ec54809bf8f37937` instead of fetched live on every run. `codebase-memory-mcp` was not installed.

### G2-8. What "faithful" means (2026-11-20, start of Phase 2)

P, the policy side of the proof, is the policy as PostgreSQL stores it: read back from `pg_policy` with `pg_get_expr`, parsed and encoded in SMT. A, the specification side, is POLICY_COMPILER section 2 written directly in SMT in `src/adce/verifier/spec.py`, which does not import `semantics.py`. `semantics.py` stays the single source of what is installed. Chosen over proving `semantics.py`'s own objects against a second rendering of themselves, which would be circular: a mutation inside `CONJUNCTS` would change both sides and never be seen. The round trip (POLICY_COMPILER section 8 step 4) is therefore part of the proof.

### D8 conditions, status 2026-11-20

1. **Met.** `install.py` installs, reads back and proves every policy in one transaction and commits only if all are FAITHFUL; the `--pre-m6-unverified` bypass is removed from the code, the Makefile and the tests, and `tests/unit/test_install_guard.py` fails if it reappears.
2. **Met.** `/v1/health` reports `verifiedPolicies`, `unverifiedPolicies` and `failedVerifications` from `consent.policy_version` and `consent.verification_result`, and counts a policy as verified only while its live text equals the proven text. It read 24, 0 and 0 after `make migrate` on 2026-11-20.
3. Unchanged: the single-source allowlist still holds only migration 005. The mutation harness takes its fragments from `semantics.py` rather than writing predicate text.
4. Unchanged: installation is not an online operation, and now holds its locks for the length of the proof as well (about 0.2 seconds of solver time for all 24 policies on 2026-11-20).

The solver is pinned to `z3-solver==5.3.3.0`, released 2026-10-29, rather than the newest release (5.4.1.0, released 2026-11-11), so that the pinned version had been public for more than two weeks; the version is recorded with every verification result.

## Gate decisions, 2026-11-21

Answered on 2026-11-20 and 2026-11-21, recorded here before the Phase 3 work that depends on them.

### G2-9. When a local result differs from CI: read, then ask

On 2026-11-20 the first local run gave `1 failed, 413 passed` where CI gave 414. The rule followed, and kept: stop, read the cause, report it, and ask before changing anything. The cause was an untracked local note (`.ai/handoff.md`) quoting the name of the pre-M6 bypass flag, which the guard test scanned; the note was reworded on request and the run gave `414 passed`. The guard test was later rewritten (Phase 2) to check that the bypass is gone, and it skips local tooling folders (`.ai/`, `.claude/`, `.obsidian/`), so a local note cannot break it again.

### G2-10. Schema patterns refuse a trailing newline by themselves

Every pattern in the JSON schemas ends `$(?!\n)`. In ECMA-262, the dialect JSON Schema specifies, `$` already means end of input; in Python's `re`, which the validator uses, `$` also matches before a final newline. `\A` and `\Z` were rejected because ECMA-262 reads `\Z` as the letter Z, which would make every other validator reject every valid document; `fullmatch` cannot be written in a schema. Recorded in SIGNING.md section 6a item 10 (commit `35f8e2c`).

### G2-11. "Physically erased" is measured twice

L3a, the primary erasure metric: the governed rows are deleted and the deletion committed, so no transaction can see them. L3b: VACUUM has removed the dead tuples from the heap. If time is short, L3b is dropped to a stated limitation, not reported as measured. WAL retention, backups and replicas remain out of scope (PRD section 7).

**Amended 2026-11-21 (S4), on measurement.** "So no transaction can see them" was wrong. L3a means no transaction *starting after the erasure commits* can see the rows. A REPEATABLE READ transaction whose snapshot predates the withdrawal keeps reading them after the deletion has committed, for as long as it stays open; E2 measures this (`rr_reads_seeing_rows_after_erasure`) and attack D2 tests it. L3b is not measured: VACUUM needs ownership or the MAINTAIN privilege, which `adce_lifecycle` does not hold, and VACUUM cannot remove tuples that an older open snapshot can still see. It stays a stated limitation.

### G2-12. A dedicated ingestion role

Ingestion connects as `adce_ingest` (migration 022): not the owner, not a superuser, no `BYPASSRLS`, no access to schema `app`. It may read the signing registry and reference data, read and insert principals, artefacts and their purpose and category rows, update only `consent_artefact.status`, and insert audit events and erasure tasks. Chosen over running ingestion as the owner, whose power includes dropping policies. Invariant tests pin its exact grants.

### G2-13. The seed goes through ingestion in-process

FIXES item 12: the seed signs each artefact and withdrawal and POSTs it to the FastAPI application in-process (the real route handlers, no network, no container rebuild). Governed rows are still loaded by the bootstrap superuser, the only role allowed to write historical `collected_at` (migration 018). One real HTTP smoke test against the running container is added with the demonstration.

### G2-14. The signed format freezes in Phase 3

After a last read of SIGNING.md, the format freezes when the seed first signs fixtures through ingestion. The freeze date and commit are recorded in SIGNING.md section 6a. From then on a format change is `adce-v2`, with new vectors. **Done 2026-11-21:** SIGNING.md was read once more (the only change found was an example that showed `"supersedes": null`, corrected), and the format froze with commit `4078be7`, which made the seed sign and post every fixture through ingestion; branch CI run 44844857857 ingested 207 artefacts and 16 withdrawals.

### G2-15. The erasure worker's access to principals

See the dated amendment under D5: `SELECT (principal_id, cm_handle)` and `UPDATE (cm_handle)` on `consent.data_principal` only, the principal id carried in the erasure task, and pg_cron verified to run jobs as `adce_lifecycle`. If the column-scoped grant had not been enough, the work would have stopped for a decision rather than widening further.

### Scope note: the server is PostgreSQL 17.11, not 17.2

`docker/postgres/Dockerfile` starts `FROM postgres:17.2` and the compose file tags the image `adce-postgres:17.2`, but the running server reports 17.11 (`SHOW server_version`, `postgres --version`, 2026-11-21): installing `postgresql-17-cron` from the PGDG repository upgrades the server package with it. Every result records the version the server reports. Pinning the server package needs an image rebuild and is not done in this sprint; the tag is misleading until then.

### Scope note: the audit hash chain starts in Phase 3

Migration 023 builds the hash-chain trigger now (FIXES.md item 7), because Phase 3 writes the first consent events and a chain backfilled later would have a period in its own history when it was not a chain. The chain head lives in a one-row table updated under an advisory lock, and `UNIQUE (prev_hash)` makes a fork impossible. Verification endpoints, the head export and the group E attacks stay in Tier 2.

---

## D9. F1: how the staleness bound is declared, and what the fence worker is

Added 2026-11-21, with feature F1 (FEATURES_V2.md). Three choices were put to the gate (G2) and answered as recommended; the rest are implementation decisions recorded here.

**Gate choices.**

1. *The clock is unchanged.* The age term is `clock_timestamp() - transaction_timestamp()`. S1 (a per-statement clock) was not adopted, so D7 stands. The verifier already models `transaction_timestamp()` as `t_tx <= t`, so the term is provable.
2. *The bound is a session setting with a policy default.* `app.max_stale_seconds`, declared per session like the purpose, 5 seconds when unset or empty. The owner role cannot set a database or role default for a custom setting (`ALTER ROLE ... SET` is refused), so the default lives in the policy text. A session can raise its own bound. That is stated everywhere it matters: mechanism 1 is a guard that depends on the session's cooperation, and mechanism 2, the fence worker, is the bound that does not. The fixed-ceiling alternative (a session may only lower the bound) was offered and not chosen; it remains an option and would add `LEAST` to the encoder.
3. *The baseline is main without the conjunct, in the same harness.* The `v1-baseline` tag (2026-11-02) predates signed ingestion, the benchmark harness and the large seed, so it cannot produce this seed or run these harnesses. Its stale-reader behaviour is D2's, which the baseline arm shares.

**Implementation decisions.**

- *The comparison is strict (`<`).* A bound of 0 then admits nothing deterministically (F1.7), where `<=` could admit when the clock reading equals the transaction's start. A negative bound admits nothing; a value that is not a non-negative integer within 32 bits makes the policy raise, so the statement returns nothing rather than falling back to the default.
- *The conjunct is outside the `EXISTS` and first in the `AND`*: it reads nothing of the row or the artefact, and a session past its bound then skips the per-row consent lookups. It is in every `adce_app` policy, writes included, and not in the erasure role's policies (`ERASE_CONDITIONS`), which must find rows whatever the age of their transaction.
- *The verifier caught a modelling error in my first encoding.* The text-to-integer cast of a malformed setting was first modelled as NULL; `COALESCE` then replaced it with the default, while PostgreSQL raises. The proof reported OVER_PERMISSIVE and the installer refused the policies. The encoder now collects the conditions under which evaluation raises and the whole expression is then neither TRUE nor FALSE (exact where the raising operand comes first, as here; conservative elsewhere). `NULLIF`, `COALESCE`, the text cast and `make_interval(secs => ...)` are new in the encoder.
- *The fence row is written by a trigger* on the artefact's status (migration 027), SECURITY DEFINER with a fixed `search_path`, so every path that withdraws fences it and `adce_ingest` needs no grant on the table. There is no foreign key, so seed and test cleanup need not know about it.
- *`adce_fence` is outside the data path.* SELECT and a column-level UPDATE on the fence table, INSERT on the audit log, nothing else (F1.6). `pg_signal_backend` and `pg_read_all_stats` cannot be granted by the owner, so `make migrate` grants them as the bootstrap superuser (`python -m adce.lifecycle.fence_worker provision`), `WITH INHERIT TRUE` because the role is NOINHERIT; without it the grants had no effect.
- *The worker decides once, then acts.* Phase A writes a `FENCED` event for each chosen session (pid and backend start) and records the chosen sessions on the fence row, in one transaction; phase B signals each if the same backend (same pid and start time) is still there; phase C marks the fence processed. A crash between phases is resumed without choosing again, without a duplicate event and without a signalled session lacking its audit entry (F1.8, both crash points).
- *Cancel does not end an idle session.* `pg_cancel_backend` interrupts a running query; a session idle in a transaction, the commonest stale reader, has none. The default action `cancel` leaves it alone (tested); only `terminate` ends it.
- *`backend_xmin` is conservative.* Any older open transaction with an xid holds every later snapshot's xmin back, so a session that began after the withdrawal can match a fence. The harness measures it (every fresh session in the variant with an older writer), and F1.5 controls for it.
- *`consent.processing_log` is never written*, so the share of fenced sessions that had touched the withdrawn lineage comes from the harness's own client logs.
- *Not covered:* supersession and expiry do not fence (a withdrawal does); the age is the transaction's, not the snapshot's, so a long READ COMMITTED transaction, whose snapshots are fresh, also stops returning governed rows once it is older than its bound.

---

## D10. F2: what sealing the constraint channels does in this schema

Added 2026-11-21, with feature F2 (FEATURES_V2.md). PostgreSQL does not apply row security to unique and referential-integrity checks, so a session that may write a row of its own can probe for rows it may not read. The analyser (`src/adce/seal/analyser.py`) enumerated the channels this schema actually had, by probing as `adce_app` against a hidden row, before any design:

1. **The primary keys** of the four governed tables. They are `GENERATED ALWAYS` identities, which stops a plain explicit value but not `INSERT ... OVERRIDING SYSTEM VALUE`, and `adce_app` held INSERT on the id columns. A duplicate key said a hidden row held the id; `ON CONFLICT DO NOTHING` said it with no error at all (rowcount 0 against 1). A session with no purpose declared was refused by the row policy first, so it learned nothing; the channel needed a purpose and a lineage of one's own.
2. **The foreign keys between governed tables** (`account.customer_id`, `loan_application.customer_id`, `txn.account_id`). A row inserted under, or moved onto, a hidden parent was accepted; one under a missing parent was refused.
3. **The delete direction** of the same keys: deleting a parent says whether it has children the session cannot read (for example transactions of a category the artefact does not cover).

**Choices.**

- *Class 1 is closed by privilege, not by rescoping.* The keys are surrogate identities that nothing supplies (the seed loader is the superuser), so `adce_app` loses INSERT and UPDATE on them. Rescoping to `(lineage_id, key)`, the other close in FEATURES_V2, changes application semantics and was not needed. A natural key that had to stay global would be registered in `consent.sealed_constraint` with a reason and counted as a residual one bit per attempt; none exists here.
- *Class 2 is closed by an RLS-aware check beside the native key, not by a composite key and not by replacing the key.* A first draft made the keys composite with the lineage; it broke a scenario the project supports (one principal, two lineages, an account of one referencing the customer of the other: the erasure worker keeps the parent), and two existing tests said so. Replacing the key with a trigger would lose global referential integrity. So the native key stays, and an AFTER trigger on the child, running as the session (so row security applies to its look at the parent), refuses a reference to a parent the session cannot see with the very error the native key gives for a missing parent: same SQLSTATE, message, constraint name and detail form. A parent of another lineage that the session can read is still a valid reference. A first version of the check used dynamic SQL and made batched inserts 8 times slower; each key now has its own generated function with static SQL (1.38 times for a batch, 1.09 for a single insert).
- *Class 3 is stated, not closed.* The delete direction is one bit per attempt and referential integrity has to be global. It is asserted by a test (F2.5), not denied. No rate limit is built.
- *The error surface is a layer, not a rewrite.* Native errors cannot be rewritten by PostgreSQL. `adce.db.errors.refusing()` turns any integrity failure into one `ConstraintRefused` (one SQLSTATE of our own, one message, no detail, hint, constraint name or chained cause) for a client that goes through `adce.db`, and `adce.api.errors` gives a stray one a fixed 409. A client that sends SQL on its own connection sees PostgreSQL's native errors. Timing is out of scope.
- *Generated, then committed.* Migration 028 is the planner's output on the schema as it was (`python -m adce.seal.planner --write`). Every constraint it touches is registered in `consent.sealed_constraint` with its class, resolution, reason and the SQL that undoes it; the undo SQL is for the tests, which rebuild the v1 schema inside a transaction that rolls back, and the application role cannot read it.
- *Invariant checks 9 and 10* (`make seal-check`, run by `make verify` and by the suite): no open channel, every unique key lineage-prefixed or registered, and the sealing trigger functions return `trigger` and contain no INSERT, UPDATE or DELETE.
- *No effect on the faithfulness proof.* F2 changes which side effects reveal rows the predicate does not admit, not which rows it admits.

---

## D11. F5: time travel through a role, not a setting

Added 2026-11-21, with feature F5 (FEATURES_V2.md). Two choices were put to the gate (G2) and answered as recommended.

1. *The guardrail is structural, and the denial is recorded only where the project controls the path.* FEATURES_V2 says `adce_app` setting `app.as_of` 'is recorded as an `AS_OF_DENIED` event'. PostgreSQL has no hook on SET of a custom setting, so the database cannot log it. Instead the auditor has its own role and its own read policy over the history tables, and `adce_app`'s policies have no as-of branch at all: the setting is inert for it, stronger than 'ignored' because there is nothing to ignore. The verifier proves that: the auditor's policy is proved faithful to its own specification, `adce_app`'s to the specification that has no as-of, and mutation M15 (give `adce_app` the auditor's policy) is detected as OVER_PERMISSIVE, which shows the guardrail is in the enforcement path and not in the API. `AS_OF_DENIED` is written when a replay request is made over the API on behalf of a role other than `adce_auditor` (403). The database-level SET is not logged, and that is stated everywhere it matters.
2. *`app.as_of` is integer epoch seconds.* The verifier models time as integers and cannot parse text such as '2026-11-20 10:00+00', so a text-to-timestamp cast would have made the policy unprovable or the proof a simplified reading. The replay endpoint (and any client helper) converts an ISO timestamp. For the same reason a version that is still held has `sys_to` NULL, not 'infinity', which the encoder can reason about exactly.

**Implementation decisions.**

- *Three history tables, not one.* A supersession that narrows purposes changes the purpose and category rows, not the artefact row, so `consent_artefact_history`, `artefact_purpose_history` and `artefact_category_history` carry system time (`sys_from`, `sys_to`) and the artefact version carries its own consent window, which is application time. Only the columns the read predicate uses are kept. Triggers are SECURITY DEFINER with a fixed `search_path`; the roles that change artefacts need no grant on the history; an UPDATE that changes nothing the predicate reads writes nothing.
- *The auditor's policy is the same six conditions over the histories at the declared instant.* A version is held at the instant when `sys_from <= instant` and `sys_to` is NULL or later, for the artefact and for the purpose and category rows. Unset or empty means no instant and nothing is admitted; a value that is not an integer raises; an instant after the evaluation instant admits nothing (refused, not clamped to now); no purpose, nothing. The role has SELECT only, no BYPASSRLS, and cannot call `set_config`.
- *The verifier grew by one `to_timestamp`, three history sorts and per-type bounds on the text cast;* the proof of the auditor's predicate is structural (both sides are written as the same existential over the history), which is why history completeness, that the history equals the state the database held at each instant, is a separate claim shown by test (F5.7: 200 random instants against states the harness recorded independently), not by SMT.
- *The history starts at migration 030.* An artefact that is ACTIVE has been ACTIVE since ingestion (state only moves forward), so it is back-dated to `ingested_at`; one that had already left ACTIVE has a transition time recorded nowhere, so its one version starts at the migration and an earlier instant is refused rather than guessed.
- *`sys_from` is the trigger's `clock_timestamp()`, taken just before commit.* An instant within that sliver of a change can show the new state before it was visible; instants are whole seconds.
- *Replay asks the policy, not a reconstruction.* `POST /v1/audit/replay` declares the instant and purpose as the auditor and counts the lineage's rows in the governed table of that category; the verdict is whether the policy admitted them. It also names the artefact version the history held then, with its purposes and categories, so a refusal can be explained. It cannot judge rows that have been erased. A recorded query shape is not replayed, because nothing writes `consent.processing_log`; the request carries the shape.
- *Costs, measured:* a few tens of microseconds per artefact on write, six history rows per ingested artefact of the benchmark's shape and one per withdrawal, and the auditor's reads cost about 1.04 to 1.24 times the application's. `adce_app`'s policy text is byte-identical to the one before F5.

---

## D12. F3: the key store is outside PostgreSQL

Added 2026-11-21, with feature F3 (FEATURES_V2.md). The choice was put to the gate (G2) and answered as recommended.

**The problem with the specified design.** FEATURES_V2 stores the wrapped data key (DEK) in `consent.lineage_key` and the deployment key (KEK) in a session setting. A base backup or WAL segment taken before a withdrawal then holds the ciphertext and the wrapped DEK, and with the KEK it decrypts after the live key is destroyed. Test F3.3, which is the feature's whole claim, would fail honestly.

**What was built.** The wrapped DEK lives in a key store outside PostgreSQL: a `lineage_keys` collection in a keys database on the second MongoDB, reached by a `key_service` user that can find, insert and remove in that collection and nothing else. PostgreSQL holds the ciphertext (`app.customer.national_id_enc`, AES-256-GCM, the lineage authenticated as additional data) and `consent.lineage_key (lineage_id, created_at, destroyed_at)`: metadata only, with no key column. A trigger on the artefact's status marks the lineage's key destroyed in the withdrawal's own transaction, so `decrypt` refuses from the moment of commit; the key is then deleted from the store (by the ingestion route right after the commit, where it never raises, and by `make shred-reconcile` as the retry for a store that was down). F3.3 holds: a copy of everything PostgreSQL holds about the lineage taken before the withdrawal is ciphertext and metadata, and the key store no longer has the key.

**Choices and deviations.**

- *Decryption is in the application (`adce.crypto.shred`), not in a SQL function.* FEATURES_V2's `app.decrypt_col`, a SECURITY INVOKER function over a session-held KEK, would need the key in the database. Tests F3.4 and F3.5 are reinterpreted: a session with no purpose gets no rows, so nothing reaches the application's decrypt; no SECURITY DEFINER function reaches a governed table (invariant check 5 stands).
- *The column is added, not converted.* `national_id_enc` is a new nullable bytea beside the existing columns, because converting a text column breaks every writer of customer rows. The designation is explicit in `consent.encrypted_column`. The seed does not populate it.
- *A destroyed flag in PostgreSQL, checked on every decrypt.* It is what makes the withdrawal take effect at commit without an atomic transaction across two systems. It costs a round trip per decrypt (measured).
- *Fail clean.* A destroyed or absent key gives `None`; a wrong or missing KEK, or a ciphertext that does not authenticate (tampered, or for another lineage), raises.
- *What it does not do* (stated in the README, OVERVIEW and the evidence): a copy of the key store taken before the withdrawal still decrypts, which is tested as the stated limit; the KEK is in the application process and a KMS or HSM is not built; losing the KEK loses every designated column; the column cannot be filtered or indexed; only a withdrawal destroys a key. This is the technique of Scope et al. (DEXA 2021), integrated with consent state and measured; it is not claimed as new, and no novelty is claimed.
- *Not covered by the proof.* The read predicate does not change. After the key is destroyed no path in this module returns plaintext for the lineage: shown by test, not by SMT.

---

## D13. History versions never end before they begin

Added 2026-12-31. Migration 034 replaces the three history trigger functions of migration 030.

**The problem.** The triggers closed a version at `clock_timestamp()`. After a backward step of the clock that could be earlier than the version's `sys_from`, so the check `sys_to >= sys_from` refused the change. For a withdrawal this rolled back the whole transaction and left the consent active: bookkeeping blocked the operation it was recording.

**What was chosen.** Close at `greatest(clock_timestamp(), sys_from)` and start the successor at the same instant. The old version becomes empty, so no instant finds it, and an updated row's next version starts exactly where the last one ended.

**Rejected.**

- *Drop the check constraint.* The history would then hold versions that end before they begin.
- *Retry in the API.* It leaves the consent active until the clock catches up, and other writers, such as the expiry sweep, would each need the same retry.
- *A logical counter instead of a time.* Auditors ask about instants, so the history needs a time.

**Cost.** After a backward step the recorded time of that change is later than the clock read, by at most the size of the step. The benchmarks in `bench/evidence/2026-11-21_f5-time-travel/` were made before this migration and were not repeated.
