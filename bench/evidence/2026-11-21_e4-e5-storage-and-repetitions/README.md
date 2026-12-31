# Remaining experiments: E4 storage and E5 repetitions (2026-11-21)

Preliminary: one machine (Windows 11, Docker Desktop, PostgreSQL 17.11). Every number below is copied from the `summary.md` and JSON files in this folder, which the scripts generated.

## E4: storage overhead (`python -m bench.e4`)

Two data sizes. `20261121T062826Z-e4`: default seed, commit `af49537`, clean tree. `20261121T063512Z-e4`: large seed (`--dataset large`), commit `25364ac`, clean tree.

| | default seed | large seed |
|---|---|---|
| app.txn rows | 9,443 | 274,017 |
| app.txn tag column bytes (`artefact_id`, `lineage_id` values) | 302,176 | 8,768,544 |
| app.txn bytes in indexes that include either column | 1,081,344 | 30,334,976 |
| app.txn total bytes | 2,777,088 | 78,774,272 |
| tags and their indexes as a share of app.txn | 49.8% | 49.6% |
| consent schema, all tables and indexes | 2,637,824 | 16,801,792 |
| audit log bytes per thousand events | 1,389,714 (224 events) | 739,057 (7,881 events) |
| MongoDB evidence, data bytes per document | 1,247 (223 documents) | 1,237 (6,681 documents) |

The tag share is an upper bound on what tagging costs: some of the indexes that include the tag columns also serve the foreign keys. At 224 events the audit log's per-event figure is dominated by fixed page and index overhead. Not done: the literature comparison, which EVALUATION.md allows only as a discussion point.

## E3 arm 3: the policy without its supporting indexes (`python -m bench.e3_arm3`)

`20261121T063953Z-e3arm3`, commit `91f664b`, clean tree, default seed, N = 20 after 3 warm-up runs. Every index on `consent_artefact`, `artefact_purpose` and `artefact_category` except `consent_artefact`'s primary key was dropped inside a transaction that rolled back, then the queries ran as `adce_app` under LOAN_ASSESSMENT. Arm 2 was timed the same way, in its own rolled-back transaction with the indexes present, so the two are comparable with each other; their absolute times are not comparable with the main E3 run, which times separate transactions on an `adce_app` connection.

| Query | arm 2 median ms | arm 3 median ms | arm 3 over arm 2 |
|---|---|---|---|
| point | 0.521 | 0.584 | 1.12x |
| range | 0.667 | 1.131 | 1.70x |
| join | 13.137 | 152.936 | 11.64x |
| full aggregate | 23.683 | 310.021 | 13.09x |

EVALUATION.md expected arm 3 to degrade sharply; it does, for every query that reads many rows, and barely for single-row lookups. Arm 4 (per-artefact policies) is not measured.

## E5: verifier repetitions (`python -m bench.e5 --repetitions 10`)

`20261121T063440Z-e5`, commit `25364ac`, clean tree, z3 5.3.3, N = 10 of every item. Each of the 12 implemented compiler mutations was detected in all 10 runs, median solver time 8 to 31.5 ms per mutation (min 7, max 35). Each of the 7 installed clauses on `app.txn` was FAITHFUL in all 10 runs, max 8 ms. The six artefact mutations are not repeated here; they are deterministic checks without solver time (`2026-11-21_mutation-and-audit-checks/2026-11-21_mutations.md`). Not done: a controlled sweep of predicate complexity; the installed policies span too narrow a range of sizes to show a trend.
