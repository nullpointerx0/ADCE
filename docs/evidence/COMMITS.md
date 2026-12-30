# Commit references

Recorded evidence and design notes name the commit they were made from. The repository history was rewritten once before publication, to remove course paperwork and a retired test key, so those commits now have new ids. The recorded files are left as they were; this table translates the ids. Branch and tag names not present in this repository belong to the earlier private one.

| Recorded as | Now | Date | Subject |
|---|---|---|---|
| `2bfded2` | `5f12303` | 2026-10-27 | M1 foundation: services, migrations, role split, session helper, seed, invariant checks |
| `01f1eb6` | `5ac6d6f` | 2026-11-01 | fix(4): freeze the signing format; bound every predicate input |
| `2221c98` | `a65eecb` | 2026-11-01 | fix(4): amend the format before the freeze takes effect |
| `27ae2e8` | `3cbcc8b` | 2026-11-01 | fix(5): seed only covered rows; drop the lifecycle table_category grant |
| `3bdaf9a` | `74b3f78` | 2026-11-01 | fix(4): signing per SIGNING.md, with JCS and committed vectors |
| `46eb210` | `70af22f` | 2026-11-01 | fix(13): remove and rotate the committed Consent Manager keys |
| `505a913` | `a1328a8` | 2026-11-01 | fix(6): the predicate reads clock_timestamp(), defined once |
| `584de31` | `d970145` | 2026-11-01 | fix(3): lifecycle role, column-scoped, with targeted erasure |
| `afb2bf7` | `143eb4d` | 2026-11-01 | chore: conditions on D8 (install-by-code) |
| `c154c35` | `d062701` | 2026-11-01 | fix(4): adce_app cannot supply collected_at; the default always applies |
| `d414ec9` | `1ac53a9` | 2026-11-01 | fix(1): lineage key for supersession |
| `e465a31` | `5065257` | 2026-11-01 | fix(5): category condition, compiled per table and checked per row |
| `ff9e6af` | `c9abb13` | 2026-11-01 | fix(13): the source layer installs with --no-index |
| `7a0caa7` | `fa3a592` | 2026-11-02 | docs: master doc, correct what views do under RLS; plain branch-diagram label |
| `17f6883` | `88094aa` | 2026-11-20 | test(A5b): demonstration of the set_config toggle no longer depends on plan |
| `35f8e2c` | `1e62a90` | 2026-11-20 | fix: trailing-newline-proof schema patterns; app cannot write audit log |
| `5caecb3` | `8d75d2d` | 2026-11-20 | fix: one definition of content_digest; specs match semantics.py |
| `0610f19` | `998ed87` | 2026-11-21 | F5 authorisation time travel: history tables and triggers, adce_auditor and its as-of read policy (proved, M15), replay endpoint, tests F5.1 to F5.8, harness, demo panel |
| `0b15d1a` | `a97f43c` | 2026-11-21 | bench: E2 under load at several withdrawal rates (python -m bench.e2_load) |
| `0fa77ae` | `b3063fc` | 2026-11-21 | evidence: second clean-clone make demo at afdecab, 711 passed, nine steps, smoke-http 11 of 11 |
| `1147e59` | `f28bee5` | 2026-11-21 | API image can be built offline from a local wheelhouse: make wheelhouse, make api-image-offline; README audit row updated |
| `25364ac` | `55fff54` | 2026-11-21 | demo: web-design-guidelines audit fixes (live regions on the audit and Scale results, Intl percent format) |
| `2899e29` | `203fb97` | 2026-11-21 | F2 constraint channel sealing: analyser, planner, generated migration 028 (primary keys out of reach, RLS-aware reference checks beside foreign keys, registry), error normaliser, API handler, tests F2.1 to F2.8 and mutations, harness, demo panel |
| `4078be7` | `6ccb1b8` | 2026-11-21 | feat(M2, M4): signed ingestion, seed through ingestion, withdrawal, erasure worker, sweep |
| `4116ffe` | `099f696` | 2026-11-21 | docs(S5): status, README, OVERVIEW and limitations brought to S3 to S5 |
| `4e53310` | `bc056c8` | 2026-11-21 | audit anchors: signed (position, head hash) records in a separate authenticated MongoDB, insert-only writer, anchored at withdrawals and on a timer, verified against every anchor; tests E6 to E10; demo panel, smoke-http and docs |
| `52200a8` | `340e87d` | 2026-11-21 | feat(E1): attack by role by state matrix, generated from the test run's own junit report |
| `6419d09` | `fc7c5a5` | 2026-11-21 | F3 crypto-shredding: key store outside PostgreSQL, AES-GCM designated column, key marked destroyed in the withdrawal transaction, deleted from the store, tests F3.1 to F3.8, harness, demo panel |
| `673eea3` | `c8ff590` | 2026-11-21 | docs: page elements table updated for the rollout |
| `71cdc4f` | `f9383c2` | 2026-11-21 | feat(seed-large): large demonstration seed on top of the default seed, Scale panel, large withdrawal |
| `79d093d` | `22081ff` | 2026-11-21 | feat(M2, M4 prep): adce_ingest role, audit hash chain from the first event; decisions |
| `7aa4c7e` | `57a969a` | 2026-11-21 | claim audit: README, OVERVIEW, ROADMAP_V2 and ARCHITECTURE no longer describe F1, F2, F3 and F5 as unbuilt |
| `84534ae` | `c92dabd` | 2026-11-21 | S1 decided at G2: not adopted, D7 stands |
| `91f664b` | `87f3b68` | 2026-11-21 | bench: E3 arm 3, the policy without its supporting indexes, in rolled-back transactions (python -m bench.e3_arm3) |
| `af49537` | `4324e20` | 2026-11-21 | bench(e4): split the summary text out of the list (lint), note page overhead at small counts |
| `afdecab` | `593650c` | 2026-11-21 | CUT items marked with one-line reasons (compile queue, E3 arm 4, E5 complexity sweep); audit panel wording |
| `b222630` | `f34786c` | 2026-11-21 | demo: stale readers panel wording |
| `b7e4c1b` | `1e966a2` | 2026-11-21 | G4 screenshots and handoff |
| `c3b6bb4` | `6591198` | 2026-11-21 | docs: record the signed-format freeze commit (4078be7) |
| `d42e07e` | `292a36b` | 2026-11-21 | final evidence: clean clone at 7aa4c7e (808 tests, demo, smoke-http, verify); UI audit status after the v2 features |
| `e505787` | `c49272e` | 2026-11-21 | bench: f1 overhead arm order option; decision D9 for F1 |
| `8166822` | `e6fe947` | 2026-11-22 | Merge tools/pgadmin: opt-in pgAdmin, and a stop helper that covers every compose profile |
| `b5552cb` | `98b0ce6` | 2026-11-22 | Publish PostgreSQL, both MongoDB instances and the API on 127.0.0.1 only; record in SECURITY_DEMO.md that the development passwords remain and are acceptable only because the ports are loopback-only |
| `b740282` | `c2c2188` | 2026-11-22 | Scale chart: no lines between different queries, absolute times beside each ratio from the recorded fields (or a notice when missing), and two sentences in How it works |
| `9ab1f34` | `d1d83ce` | 2026-11-29 | wip: run the local demo in containers (untested) |
| `4fe3479` | `b16d204` | 2026-11-30 | Merge docs/code-comments |
