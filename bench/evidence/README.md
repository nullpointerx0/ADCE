# Recorded evidence

The runs behind the numbers quoted in the documentation. Raw files are unchanged since they were recorded, so commit ids and paths inside them can be older than the current layout; [COMMITS.md](COMMITS.md) maps the commit ids. All timings are preliminary and from a single machine.

## Experiments

| Folder | What it holds |
|---|---|
| [2026-11-21_e1-attack-matrix](2026-11-21_e1-attack-matrix/) | E1: every read attack by role and consent state |
| [2026-11-21_e2-e3-withdrawal-and-overhead](2026-11-21_e2-e3-withdrawal-and-overhead/) | E2 and E3: withdrawal latency and read overhead on the default data |
| [2026-11-21_e2-withdrawal-under-load](2026-11-21_e2-withdrawal-under-load/) | E2 under load, at several withdrawal rates |
| [2026-11-21_e3-overhead-large-data](2026-11-21_e3-overhead-large-data/) | E3: read overhead on the large data set |
| [2026-11-21_e4-e5-storage-and-repetitions](2026-11-21_e4-e5-storage-and-repetitions/) | E4 storage overhead, E5 repeated proofs, and E3 without supporting indexes |
| [2026-11-21_s1-statement-clock](2026-11-21_s1-statement-clock/) | Whether a per-statement clock would speed up scans |

## Features

| Folder | What it holds |
|---|---|
| [2026-11-21_f1-bounded-staleness](2026-11-21_f1-bounded-staleness/) | F1: ending reads that started before a withdrawal |
| [2026-11-21_f2-constraint-sealing](2026-11-21_f2-constraint-sealing/) | F2: closing constraint side channels |
| [2026-11-21_f3-crypto-shredding](2026-11-21_f3-crypto-shredding/) | F3: per-lineage key destruction |
| [2026-11-21_f5-time-travel](2026-11-21_f5-time-travel/) | F5: what was authorised at a past instant |
| [2026-11-21_audit-anchors](2026-11-21_audit-anchors/) | Signed audit anchors in a second store |

## Verification and test runs

| Folder | What it holds |
|---|---|
| [2026-11-20_policy-verification](2026-11-20_policy-verification/) | First policy proofs and mutation results |
| [2026-11-21_mutation-and-audit-checks](2026-11-21_mutation-and-audit-checks/) | Mutation results and audit chain verification |
| [2026-11-21_adversarial-suite](2026-11-21_adversarial-suite/) | Access-path attacks, failing without row-level security and passing with it |
| [2026-11-21_test-stability](2026-11-21_test-stability/) | Repeated full-suite runs and an audit chain diagnosis |

## Builds and environments

| Folder | What it holds |
|---|---|
| [2026-11-20_foundation-rebuild](2026-11-20_foundation-rebuild/) | Rebuild of the first milestone |
| [2026-11-21_ingestion-and-lifecycle](2026-11-21_ingestion-and-lifecycle/) | Ingestion and lifecycle milestone |
| [2026-11-21_clean-clone-1](2026-11-21_clean-clone-1/) | First run from a fresh clone |
| [2026-11-21_clean-clone-2](2026-11-21_clean-clone-2/) | Second run from a fresh clone |
| [2026-11-21_clean-clone-3](2026-11-21_clean-clone-3/) | Final run from a fresh clone |
| [2026-11-21_large-seed](2026-11-21_large-seed/) | Loading the large demonstration data |
| [2026-11-21_offline-api-image](2026-11-21_offline-api-image/) | API image built without network access |
| [2026-11-22_compose-merge-checks](2026-11-22_compose-merge-checks/) | Port binding and pgAdmin changes tested together |
| [2026-11-30_container-test](2026-11-30_container-test/) | Isolated test of the container demo |
