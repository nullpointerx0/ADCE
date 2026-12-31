# F2, constraint channel sealing: evidence, 2026-11-21

Feature F2 (FEATURES_V2.md): an analyser and planner for the constraint channels, the generated migration 028, an RLS-aware reference check beside each foreign key, the primary keys out of the application role's reach, normalised constraint errors, invariant checks 9 and 10. Branch `v2/f2-sealing`. The choices, including a composite-key first draft that was dropped, and the limits: `docs/DECISIONS.md` D10.

## What was checked

| Check | Result |
|---|---|
| Attack tests F2.1 to F2.8 and the mutations, written first | 22 pass (`f2_tests_pytest_v.txt`); the whole suite 773 pass |
| The analyser on the v1 schema (the seal undone in a rolled-back transaction) | 7 open channels: the four primary keys and the three foreign keys between governed tables (`analyser_v1_schema.txt`) |
| The analyser on the installed schema, `make seal-check` (invariant checks 9 and 10) | no open channel; every unique key lineage-prefixed or registered (`analyser_sealed_schema.txt`) |
| Verifier on all policies | 28 of 28 clauses FAITHFUL (F2 touches no predicate), 19 of 19 mutations detected |
| `make smoke-http` against a container rebuilt with the API error handler | 11 of 11 |
| Demo panel `#seal` (`?run=seal`) | runs through the page server; the page tests pass |

## Measurements

Harness `python -m bench.f2`, run `20261121T133311Z-f2`: commit `2899e29a3656`, clean working tree, default seed (9,443 transactions), seed 20261005, PostgreSQL 17.11 (Debian 17.11-1.pgdg12+2), 100 probes per kind per arm after 10 labelled examples, 15 interleaved write repetitions of 1,000-row batches and 200 single inserts. Preliminary: one machine, one run of each cell, medians with min and max. The v1 arm is the schema before migration 028, rebuilt inside a transaction that always rolls back from the undo SQL the planner registered; the `v1-baseline` tag cannot run this harness (gate G2, 2026-11-21). Nothing is installed or left behind.

### Oracle success

An attacker as `adce_app`, with its purpose declared and one lineage of its own, sees only the outcome of its own statement. It is given 10 labelled probes (it learns which outcome means "a hidden row exists"), then classifies 100 more per kind, half aimed at a hidden row and half at nothing. 1.00 is a perfect oracle, 0.50 a coin.

| Probe | v1 | sealed |
|---|---|---|
| primary key, INSERT | 1.00 | 0.50 |
| primary key, ON CONFLICT DO NOTHING | 1.00 | 0.50 |
| foreign key, INSERT | 1.00 | 0.50 |
| foreign key, UPDATE | 1.00 | 0.50 |
| delete a parent (residual, not closed) | 1.00 | 1.00 |

The sealed outcomes are identical for a hidden row and for nothing: a privilege error for both primary-key probes, the native foreign-key error (SQLSTATE 23503, message, constraint name) for both foreign-key probes. A session that declared no purpose was refused by the row policy before any constraint was reached, in the v1 schema too (`tests/adversarial/test_f2_sealing.py::test_f2_2_sealed_a_candidate_id_cannot_be_supplied_so_nothing_is_learned`). The last row is the residual: deleting a parent says whether it has children the session cannot read, because referential integrity has to be global. It is asserted by a test (F2.5), not denied, and no rate limit is built.

### Write path (E3b)

Inserting transaction rows as `adce_app`, one rolled-back transaction per repetition, arms interleaved.

| Arm | 1,000-row batch, s, median (min, max) | single insert, ms, median (min, max) |
|---|---|---|
| v1 | 0.0429 (0.0391, 0.0509) | 0.525 (0.510, 0.562) |
| sealed | 0.0590 (0.0557, 0.0648) | 0.565 (0.532, 0.595) |

Sealed over v1: a batch 1.38 times, a single insert 1.08 times. A first version of the reference check used dynamic SQL, which is planned again for every row, and made a 200-row batch about 8 times slower than v1 (an early run with small N, not kept); each key now has a generated function with static SQL, whose plan is cached.

### Storage (E4)

Sealing adds no index and no column to a governed table. It adds one small table, `consent.sealed_constraint`, three trigger functions and three triggers.

## What F2 does not do (also in README, OVERVIEW and DECISIONS D10)

- Deleting a parent still says whether it has children the session cannot read: one bit per attempt, no rate limit built.
- No global unique constraint exists in this schema, so the class 3 constraint trigger that FEATURES_V2 designs for one is not built (F2.4 and F2.5 use the delete direction of a foreign key, the class 3 member this schema does have).
- The normalised error is a layer in the supported access path (`adce.db.errors`, the API handler). PostgreSQL's native errors cannot be rewritten and still reach a client that sends SQL on its own connection. Timing is out of scope: nothing makes a refusal take the same time as an acceptance.
- The reference check is not asked for sessions row security does not apply to (the superuser, as when the seed loads rows).
- The proof does not cover side channels; F2 does not touch the read predicate.
- One run of each cell on one machine; no confidence intervals.
