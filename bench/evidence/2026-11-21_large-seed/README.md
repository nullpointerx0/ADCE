# Large demonstration seed, 2026-11-21

`make seed-large SCALE=demo` (`python -m adce.seed.large --scale demo`), run twice on one machine (Windows 11, Docker Desktop, PostgreSQL 17.11). The `stress` profile (about 50,000 added principals) exists in the code and was **not run**.

## What it is

The default seed, built exactly as `make seed` builds it (seed 20261005, 200 principals, every `fixture-*` principal), then 5,000 `pop-NNNNNN@testcm` principals drawn from a second RNG with seed **20261122**. Proportions are the `MIX` block in `src/adce/seed/large.py`, copied into the load output (`load_demo.txt`).

Loading: every artefact and withdrawal is signed with this clone's test Consent Manager key and ingested in-process through the FastAPI routes, so MongoDB holds the raw evidence and each artefact row carries its `source_doc_id`. Governed rows are written by the bootstrap superuser with COPY, as in the default seed, because they carry historical `collected_at` values no ordinary role may supply (migration 018). Principals with no artefact cannot arrive through ingestion, which creates a principal only with its first artefact; they are written with COPY too. All data is synthetic.

## Measured

From `load_demo.txt` (first run) and `load_demo_second_run.txt` (second run):

| | first run | second run |
|---|---|---|
| checksum (dataset fingerprint plus bare principals) | `67733574121fbd94a0957e1a3133549da2c5038268f991956f085df9e13eb219` | identical |
| load time, `time make seed-large` | 5 min 55 s (load phase 352.7 s, build 1.7 s) | load phase 352.5 s |
| database size, `pg_database_size` | 110,917,299 bytes | 110,802,611 bytes |

Rows after loading: 5,206 principals (244 with no artefact), 6,162 artefacts (6,162 ingested), 519 withdrawals ingested, 4,962 customers, 10,518 accounts, **274,017 transactions**, 1,741 loan applications, 7,881 audit events, 519 erasure tasks queued.

The large population's drawn states: 2,861 active, 613 superseded chains (2 to 4 artefacts, the last ACTIVE), 503 withdrawn, 424 expired, 355 past data life, 244 no artefact. Transactions per customer with any: 4,233 customers, min 6, median 37, max 10,185, 18 customers over 1,000.

## Checked after loading

- `python -m adce.verifier.verify` (`verify.txt`): 28 clauses over the 24 installed policies, all FAITHFUL, exit 0.
- `pytest tests/adversarial/test_invariants.py tests/large` (`invariants_and_large_tests.txt`): 55 passed. `tests/large` checks that every fixture principal's artefact ids and transaction count equal those of `make seed`, that the default population's transactions are unchanged, foreign-key closure under each purpose (a visible child always has a visible parent), every state present, and every artefact with evidence.
- The whole suite on the large seed (`suite_on_large_seed.txt`): `pytest tests/unit tests/adversarial tests/integration tests/large`, 682 passed, with one test deselected, `test_health.py::test_reseeding_keeps_the_proof_records`, because it reloads the default seed by design.

`make test` and CI are unchanged: they load only the default seed, and `tests/large` is not on their paths. `make seed` restores the default seed.
