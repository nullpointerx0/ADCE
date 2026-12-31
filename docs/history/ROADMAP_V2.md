# Roadmap, revised

Replaces ROADMAP.md from M2 onward. M1 is complete. The revision reflects three things: work that landed early in M1, the decisions in DECISIONS.md, and the five features.

Weeks are indicative. The ordering is not.

**Status and schedule, 2026-11-20.** Items marked `[x]` are built and tested on `main`. Everything else in this file is designed, not built. Work now runs in three tiers against a hard deadline of 2026-12-04 (DECISIONS.md, gate decisions of 2026-11-20): Tier 1 is the honesty sweep, M6, M2 with M4, the E2 and E3 harness and the demo; Tier 2 is the rest of M3, M5 and the remaining experiments; Tier 3 is the five features F1 to F5. Feature freeze is 2026-12-01; any Tier 3 feature not fully tested and merged by then stays designed, not built.

## Before M2: the decision gate (now)

Not a milestone, a gate. Nothing in M2 should start until these are done, because each one changes code that M2 writes.

- [x] FIXES.md item 1, lineage key. Changes the predicate, so it comes first
- [x] FIXES.md item 2, write policies
- [x] FIXES.md item 3, lifecycle role
- [x] FIXES.md item 4, signing per SIGNING.md. Format settled 2026-11-01; the freeze takes effect when item 12 signs the first fixture (SIGNING.md section 6a)
- [x] FIXES.md item 5, category condition
- [x] FIXES.md item 6, `clock_timestamp()`
- [x] FIXES.md item 7, audit hash trigger pulled into M2 (migration 023, 2026-11-21)
- [x] FIXES.md item 13, remove and rotate the committed test key
- [x] FIXES.md item 15, confirm CI has run, then tick the last M1 box. Observed with `gh run list`: workflow `ci` passed on every push since 2026-11-01, latest on `main` at `7a0caa7` (run 41369962387)

FIXES.md item 12 (rebuild the seed through ingestion) is deliberately **not** on this list: it needs the M2 ingestion path, which does not exist yet, so it lands with M2 ("Seed rebuilt through real ingestion" below). What the gate needs from signing is that the format is settled, and it is; it freezes when item 12 signs the first fixture.

M0 (the research-gap verification) runs in parallel, since it needs reading rather than code, and its outcome affects what the report claims rather than what the code does. Log in `docs/history/M0_GAP_LOG.md`, decision rule per DECISIONS.md D5.

## M2. Ingestion and evidence (weeks 3 to 5)

**Status, 2026-11-21: built, except the format adapter and the compile queue.** Evidence: `bench/evidence/2026-11-21_ingestion-and-lifecycle/`.

Unchanged in intent, larger in scope because of the gate.

- Format adapter in `src/adce/ingest/adapters/`, so the official Consent Manager format can arrive later as a second adapter
- Signing per SIGNING.md, including the JCS implementation tested against the RFC vectors
- Strict order: verify, store raw, project in one transaction. A failed signature writes nothing to PostgreSQL; it is recorded in MongoDB `cm_messages`, truncated, best effort, rate limited per source (SIGNING.md section 3)
- Replay and conflict handling by content digest: same id same content gives 200, same id different content gives 409
- Supersession per D4, lineage inherited, cross-issuer supersession rejected
- Second Consent Manager with an ES256 key in the registry and the seed
- Audit hash trigger (pulled from M5), with the advisory lock before the predecessor read
- Compile queue table, `FOR UPDATE SKIP LOCKED`. **CUT** (unless time remains at the very end): policies are compiled and proved at installation, so no worker would claim a queued task
- Reconciliation job for a crash between MongoDB and PostgreSQL
- Seed rebuilt through real ingestion
- Group F attacks F1 to F10

**Done when:** a signed artefact goes in and comes back byte-identical from `/raw`, a tampered one is rejected with nothing written anywhere, a replay changes nothing, and signature vectors V1 to V15 pass.

## M3. Enforcement completion (weeks 5 to 7)

M1 delivered forced RLS, the hand-written policies, the supporting indexes, attacks A1 to A3, A6 and group C, so what remains is smaller than the original roadmap assumed.

- Category conjunct installed and tested against fixture F6
- Write policies for `adce_app`, delete policy for `adce_lifecycle`, tests D9 to D11
- A4, the pooled-connection leak, and the pool reset hook running `DISCARD ALL` on return
- A5, purpose change mid-transaction
- Group B: plain versus `security_invoker` views, joins, subqueries, CTEs, `EXISTS`, `COPY ... TO STDOUT`, aggregates, and the absence of `SECURITY DEFINER` functions and materialised views over governed tables
- Invariant checks 8 and 11, and the replacement check 2
- Plan verification: confirm the policy subquery uses the lineage index, ideally index-only

**Checkpoint, and it is a real one:** if enforcement is not solid at the end of week 7, cut F3 and F4 now rather than squeezing M4 or M6. The features are the optional part. M4 and M6 are the contributions.

## M4. Lifecycle (weeks 7 to 9)

**Status, 2026-11-21: built, except `POST /v1/lifecycle/run`; the D2 window's measurement is experiment E2.** The erasure worker is a Python process (it holds the pepper); the sweep runs on pg_cron as `adce_lifecycle` once scheduled.

- Withdrawal endpoint, one transaction: status WITHDRAWN, `WITHDRAWN` event, erasure task queued, fence row inserted if F1 is in. Returns `excludedAt`, the commit timestamp, which is where the latency measurement starts
- Erasure job as `adce_lifecycle`, resumable, idempotent, writes `ERASED`, leaves the minimal `processing_log` record per D5
- Handle pseudonymisation and fingerprint redaction per FIXES.md item 10
- Expiry and data-life sweep on pg_cron, plus `POST /v1/lifecycle/run` for tests
- Group D, with D2 measured at both isolation levels and reported rather than hidden

## M5. Audit chain completion (weeks 9 to 10)

**Status, 2026-11-21: built, including signed anchors in a second MongoDB (`src/adce/audit/anchor.py`, `bench/evidence/2026-11-21_audit-anchors/`); the designed `audit_archive` of old entries is not built.** Verification walks the prev_hash links and recomputes each hash (`src/adce/audit/chain.py`), `POST /v1/audit/verify`, `GET /v1/audit/head`, `make verify`; group E in `tests/adversarial/test_group_e_audit.py`. Evidence: `bench/evidence/2026-11-21_mutation-and-audit-checks/`.

Smaller, since the trigger moved to M2.

- `POST /v1/audit/verify` walking the chain, reporting the first bad entry
- `GET /v1/audit/head` for external anchoring
- Group E, including E3 (chain rebuilt after an edit) and E4 (tail truncated), both of which are expected to pass verification and exist to show that a hash chain cannot detect them alone
- MongoDB `audit_archive` (old entries). Not built; the anchors above are what was built for the chain's tail and rewrite limits

## M6. Compiler and verifier (weeks 9 to 12) — the main contribution

**Status, 2026-11-21: built, except the `/v1/policies` endpoints and the F4 part (M12 to M14), which waits for the cut feature (M11 and M15 are built, with F1 and F5).** Generated policies are proven at installation; `/v1/health` reports `unverifiedPolicies: 0`. Evidence: `bench/evidence/2026-11-20_policy-verification/`.

Runs in parallel with M5. This is the milestone that must not be compressed.

- `semantics.py`, the single written definition, now carrying the lineage condition, the category conjunct, `clock_timestamp()`, and the F1 staleness bound
- Policy IR with `to_sql()` and `to_smt()` per conjunct kind, a missing renderer being a build failure
- Z3 in both directions, schema invariants as assumptions including at-most-one-ACTIVE-per-lineage, timeout giving `UNKNOWN` which never counts as a pass
- Counterexample decoding, including the reproducing SQL script
- The re-parse round trip from POLICY_COMPILER section 8 step 4. This is the step most likely to be dropped under pressure and it is the difference between proving the IR and proving what the database runs
- Mutations M1 to M10, plus M11 and M15 and, if the features survive, M12 to M14
- Negated predicate generation for the lifecycle delete policy, from the same source

**Done when:** generated policies replace the hand-written ones with no change in adversarial results, and `/v1/health` reports `unverifiedPolicies: 0`.

## M6b. Features (Tier 3: planned, not built)

As of 2026-11-21: F1, F2, F3 and F5 are built, tested, measured and merged (tags `v2.0-f1`, `v2.0-f2`, `v2.0-f3`, `v2.0-f5`); F4 was cut at gate G2. The text below is the plan as written on 2026-11-20. Under the tiered schedule they come after Tier 1 and Tier 2, and any feature not fully tested and merged by the 2026-12-01 freeze is reported as designed, not built. The Tier 3 build order was F1, F2, F5, F3, F4 (F4 cut); it supersedes the numbered order below, whose contents still apply.

Ordered by what each one blocks. F1 and F5 touch `semantics.py`, so they land while M6 is active rather than after it.

1. **F2 first (built 2026-11-21, branch `v2/f2-sealing`)** (week 10). It touches no predicate and no proof, so it is the one feature that cannot destabilise M6. Analyser, planner, generated migration, error normalisation, checks 9 and 10, group H
2. **F1 second (built 2026-11-21, branch `v2/f1-staleness`)** (weeks 10 to 11). New conjunct kind, fence table, fence worker, role `adce_fence`, mutation M11, group G
3. **F5 third (built 2026-11-21, branch `v2/f5-time-travel`)** (weeks 11 to 12). History tables for the artefact and its purposes and categories, trigger, role `adce_auditor`, as-of conjunct with the `current_user` guard inside the predicate, replay endpoint, mutation M15, group K
4. **F4 if time** (week 12). **CUT 2026-11-21 (gate G2):** it generalises the enforcement key from one lineage to every artefact of the principal, which rewrites all policies and the F5 auditor predicate, adds `principal_id` to every governed row, changes erasure semantics under rule R3 (withdrawing one artefact no longer erases rows another still covers), and breaks existing multi-lineage tests, with a high risk to the verifier proof and to the Tier 1 and 2 suites near the freeze. Not started, no branch; reopen only on the conditions in README Limitations. `principal_id` on governed rows, resolution rules R1 to R6, conflict ledger, two-quantifier predicate, mutations M12 to M14, group J
5. **F3 if time (built 2026-11-21, branch `v2/f3-crypto-shredding`)** (week 12 to 13). Key tables, designated columns, `decrypt_col`, key destruction inside the withdrawal transaction, group I

**Hard rule:** no feature lands without its required tests from TESTING_V2.md section 4. A feature with partial tests is worse than no feature, because the comparison table then contains a column you cannot defend.

## M7. Evaluation (weeks 12 to 14)

**Status, 2026-11-21: harness built; E2 and E3 have a preliminary run (one client, idle load, one data size, v1 arm only).** Evidence: `bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`. Since then: E2 under load and rates (`2026-11-21_e2-withdrawal-under-load/`, a different harness, not comparable with the idle run), E3 at a second size and arm 3, E1's matrix, E4 and E5 repetitions are measured. E3 arm 4 (an alternative design the claim does not depend on) and E5's complexity sweep (it bounds policy elaborateness; the repetitions and mutation table carry the claim) are CUT unless time remains at the very end; the v2 arm and the figures script are not started.

Both arms, per EVALUATION_V2.md. E1 to E5 on each, plus E2b, E3b, E6 to E9 for whichever features are in. Five figures, generated by a committed script.

Tag `v1-baseline` and `v2-features` before measuring, and do not commit to either branch during the measurement window, or the manifest's commit hashes stop meaning anything.

## M8. Write-up (weeks 13 to 15)

- Related work naming Konstantinidis et al., the compliance-policy study, and Sieve, with the M0 log as its basis
- Per-feature prior art: XACML combining algorithms for F4, Scope et al. for F3, the PostgreSQL documentation for F2's underlying behaviour, PostgreSQL 18/19 application-time features for F5
- The five figures, with the simulated cache arm labelled as simulated everywhere it appears
- Limitations, stated plainly: superusers bypass enforcement; backups and replicas are not erased unless F3 is in, and then only from key destruction onward; timing channels are out of scope; the proof covers the predicate and not PostgreSQL, not side channels, not key state, not trigger correctness; enforcement granularity is the table
- Demo script: declare a purpose, switch it, withdraw, watch exclusion, run the sweep, break the audit chain, restore a pre-withdrawal backup and fail to decrypt if F3 is in
- A repository someone else can clone and reproduce from, with `make keys` as the first step

## Cut list, in order

1. MongoDB audit archive (replaced by built anchors; the archive of old entries is not built)
2. F3 crypto-shredding
3. F4 multi-Consent-Manager resolution
4. Per-artefact specialisation experiment
5. Portability extension

## Never cut

The adversarial suite. The verifier's mutation tests. E2. E2b, because it is the only experiment that produces a number the baseline cannot produce at all, and without it the v1-versus-v2 comparison has no headline.
