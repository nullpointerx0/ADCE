# Roadmap

Fourteen weeks. Each milestone has a definition of done that is checkable, not a feeling.

Build in this order. The dependency that matters: enforcement must work and be proven unbypassable before anything is measured, because performance numbers for a leaky system are meaningless.

**Status, 2026-11-20.** Ticked boxes are built and tested on `main`; each tick names its evidence. Unticked boxes are designed, not built. From M2 onward the plan is superseded by `ROADMAP_V2.md`, which records the same status.

---

## M0: Verification of the gap (week 1, before any code)

Not optional. An earlier version of this project claimed a gap that turned out to be occupied.

- [ ] Read in full: Konstantinidis et al. PVLDB 2021; Compliance in Databases arXiv 2604.15861; Sieve arXiv 2511.14629.
- [ ] Search Scholar for work citing each of the three, filtering for consent artefacts, policy generation, and withdrawal latency.
- [ ] Check whether the Data Protection Board has published a Consent Manager technical standard.
- [ ] Write one paragraph stating exactly what each covers and what ADCE adds. If that paragraph is not convincing, rescope before building.

**Done when:** the paragraph exists, dated, with search dates recorded in the project log.

---

## M1: Foundation (weeks 1 to 3)

- [x] Docker Compose with pinned PostgreSQL, MongoDB and API services.
- [x] Migrations `001` to `00n` creating schemas, roles, consent tables, governed tables, grants.
- [x] `adce_owner` and `adce_app` roles with the privilege split in `docs/design/DATA_MODEL.md` section 9.
- [x] Session helper that refuses to open a connection without a declared purpose.
- [x] Seed generator producing principals, artefacts and governed rows from a fixed seed.
- [x] Invariant checks from `docs/evaluation/TESTING.md` section 3 running in CI. Observed with `gh run list`: workflow `ci` passed on every push from 2026-11-01, latest on `main` at `7a0caa7` (run 41369962387, `414 passed`).

M1 also delivered work planned for M3: forced RLS on every governed table, the first policies, their supporting indexes, attacks A1 to A3, A6 and C1 to C6, pg_cron, pgcrypto and `/v1/health` (commit `2bfded2`).

**Done when:** `docker compose up && make migrate && make seed && make test` succeeds on a clean machine, and the invariant checks pass.

---

## M2: Ingestion and evidence (weeks 3 to 5)

- [ ] Artefact schema validation and the adapter interface. (Schema validation is built inside `src/adce/ingest/signing.py`; the adapter interface is not.)
- [x] Signature verification over canonical signed fields. Built as a library per `SIGNING.md`: `src/adce/ingest/signing.py`, 47 committed vectors (V1 to V46 and V6b), `tests/unit/test_signing_vectors.py` (commits `3bdaf9a` to `c154c35`). No HTTP endpoint calls it yet.
- [x] MongoDB evidence write, raw string preserved byte for byte. (2026-11-21; `test_a_signed_artefact_round_trips_byte_identical`)
- [x] Projection into PostgreSQL in one transaction with purposes, categories and the `GRANTED` event, as `adce_ingest`.
- [x] Idempotent replay, conflict detection by content digest, supersession.
- [x] `POST /v1/artefacts`, `GET /v1/artefacts/{id}`, `GET /v1/artefacts/{id}/raw`.
- [x] Group F adversarial tests passing, over HTTP (`tests/integration/test_ingestion.py`).
- [x] Reconciliation job for evidence without projection (`python -m adce.ingest.service reconcile`).

**Done when:** a signed artefact round-trips, a tampered artefact is rejected with nothing written anywhere, and replay is idempotent.

---

## M3: Enforcement (weeks 5 to 7)

This is the point where the system either works or does not.

- [x] Hand-written reference policy for one governed table, to establish the predicate shape before the compiler generates it. Migration 005; since replaced by policies rendered from `semantics.py` (DECISIONS.md D8).
- [x] Forced RLS on all governed tables with policies granted to `adce_app`. Invariant check 1 and check 2, `tests/adversarial/test_invariants.py`.
- [x] Policy-supporting indexes. Invariant check 6.
- [ ] Groups A, B and C of the adversarial suite passing. Group C passes (C1 to C6). Group A passes except A5, which is not written. Group B has only B10; B1 to B9 are not written, apart from B5's assertion as invariant check 5.
- [x] The pooled-connection leak test (A4) passing, which usually requires fixing session handling. `test_purpose_does_not_leak_to_next_pooled_request`.
- [ ] Documented behaviour for superuser (C2) and for the plain versus `security_invoker` view difference (B2). C2 is documented and tested (`test_c2_superuser_is_not_filtered_documented_limitation`); B2 is not tested.

**Done when:** every attack in groups A, B and C is blocked or documented as an accepted limitation with a reason.

**Checkpoint:** if enforcement is not solid by the end of week 7, drop the specialisation experiment and the portability extension rather than compressing M4 or M6.

---

## M4: Lifecycle (weeks 7 to 9)

Built ahead of M4: the `adce_lifecycle` role and its erasable `SELECT` and `DELETE` policies, tested by attack D9 (commit `584de31`). Nothing yet runs them.

- [x] Withdrawal endpoint: status change, audit event and erasure task in one transaction. (2026-11-21)
- [x] Erasure job over queued tasks, idempotent and resumable: `adce.lifecycle.worker`, `FOR UPDATE SKIP LOCKED`, children before parents.
- [x] Expiry and data-life sweep: `consent.lifecycle_sweep()`, runnable on pg_cron as `adce_lifecycle`.
- [x] Minimal processing record retained after erasure, with no principal identifier: the ERASED event holds peppered digests over identifiers and the handle is replaced by a peppered HMAC (DECISIONS.md D5).
- [ ] Group D adversarial tests passing, including the D2 long-transaction behaviour measured rather than assumed. D1, D2 (both isolation levels, as tests), D3, D5, D6, D7, D9, D10 and D11 pass; the D2 window is measured by experiment E2 (Phase 4).

**Done when:** withdrawal excludes data on the next query, erasure physically removes rows, and the D2 window is characterised at both isolation levels.

---

## M5: Audit chain (weeks 9 to 10)

- [x] Canonical serialisation fixed and documented (migration 023, DATA_MODEL.md section 8).
- [x] Insert trigger with advisory lock, genesis entry handling (migration 023, pulled forward per FIXES.md item 7; 50 concurrent inserts form one chain).
- [ ] `POST /v1/audit/verify` and `GET /v1/audit/head`.
- [ ] Group E tests, including E3 and E4 which demonstrate the truncation limit.
- [x] Anchors in a separate MongoDB instead of an archive of old entries (2026-11-21, `adce.audit.anchor`); the archive of old entries itself is not built.

**Done when:** a single-row edit is detected at the correct entry, concurrent inserts do not fork the chain, and the truncation limitation is demonstrated in a test rather than described in prose.

---

## M6: Compiler and verifier (weeks 9 to 12, overlapping M5)

The contribution. Protect this time.

- [x] `semantics.py` as the single source for authorisation semantics. (Phase 2, 2026-11-20; evidence `bench/evidence/2026-11-20_policy-verification/`.)
- [x] IR with `to_sql()` and `to_smt()` per conjunct kind. As built, the SMT side is rendered from the policy text PostgreSQL stores, parsed back into a tree (POLICY_COMPILER section 3).
- [x] Z3 encoding with artefact schema invariants as assumptions. Every `semantics.ASSUMPTIONS` entry has an encoder, and a proof is refused when an enforcing constraint is missing.
- [x] Both directions checked: over-permissive and under-permissive, reported separately.
- [x] Counterexample decoding including `reproSql` (`test_counterexample_reproduces_against_the_seed`).
- [x] Round-trip check: re-parse rendered SQL and confirm it matches the verified IR before installing. Built as the proof itself: P is parsed from `pg_policy`.
- [x] Mutation harness with all compiler and artefact mutations from `docs/design/POLICY_COMPILER.md` section 7. All 20 implemented ones detected (M11 with F1, M15 with F5, 2026-11-21); M12 to M14 deferred to Tier 3 with their features.
- [ ] `POST /v1/policies/compile`, `GET /v1/policies/{id}/verification`. Not built: verification runs at installation and from `make verify`.

**Done when:** the generated policy replaces the hand-written one with no change in adversarial outcomes, and every mutation in the table is either detected or reported as missed.

---

## M7: Evaluation (weeks 11 to 13)

- [ ] Workload generator mixing queries with lifecycle events at configurable rates.
- [ ] E1 correctness matrix.
- [ ] E2 withdrawal path, across load levels, isolation levels and withdrawal rates, with the long-transaction variable.
- [ ] E3 query overhead across four arms with plans captured.
- [ ] E4 storage overhead.
- [ ] E5 verifier effectiveness and cost.
- [ ] Results written to `bench/results/<timestamp>/` with `meta.json`.

**Done when:** every number that will appear in the report is traceable to a results file.

---

## M8: Write-up (weeks 12 to 14)

- [ ] Related work engaging the three closest papers by name and stating the distinction.
- [ ] Results with figures generated from the harness output.
- [ ] Threats to validity from `docs/evaluation/EVALUATION.md`.
- [ ] Limitations stated plainly: superuser bypass, backups and replicas not covered, side channels out of scope, proof covers the predicate and not the engine.
- [ ] Demo script: purpose switch, withdrawal, erasure, chain break.
- [ ] Repository cleaned, README accurate, reproducible from scratch.

**Done when:** someone else can clone the repository and reproduce a result.

---

## Cut list, decided now rather than in week 12

If time runs short, cut in this order:

1. Per-artefact specialisation experiment (E3 arm 4). **CUT** 2026-11-21 (unless time remains at the very end): an alternative design the claim does not depend on.
2. Audit anchors in MongoDB (built 2026-11-21).
3. The Sieve-style caching comparison arm in E2, replaced by the TTL simulation.
4. The consent portability extension, which was never in the core scope.

**Never cut:** the adversarial suite, the verifier mutation testing, or E2. Those three are the project.

---

## Stretch, only if everything above is done

- Consent portability: conflicting artefacts from two Consent Managers over the same data, and the resolution semantics.
- Erasure reaching backups through per-principal key destruction.
- Policy-aware query planning: whether the planner can use artefact state to prune earlier.
