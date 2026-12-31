# test_f2_7 and the full suite: repeated runs, 2026-11-21

## The F2 test that failed once

`tests/adversarial/test_f2_sealing.py::test_f2_7_a_unique_constraint_that_is_not_lineage_prefixed_or_registered_fails_the_build`
failed once in one full-suite run on 2026-11-21 and passed in three reruns.

| Run set | Result |
|---|---|
| In isolation, 60 consecutive runs, tree as at d42e07e plus Part A, before the change below (`f2_7_isolated.log`) | 60 passed, 0 failed |
| Full suite, 5 consecutive runs after the change below (`full_suite_runs.md`) | the test passed in all 5 |

Observed failure rate: 1 failure in the runs made before this investigation (the original), 0 in 60 isolated and 5 full-suite runs here. The
original failure was not reproduced, so its cause is **not proven**.

One data dependence was found and shown: the test added `UNIQUE (phone)` to `app.customer`, which cannot be built while two customers share a
phone, and the demo scripts (`demo/live_common.py`) and several tests insert customers with the fixed phone `+91-00000-00000`. With two such
rows present the statement raises `UniqueViolation: could not create unique index "f2_probe_unique"` (demonstrated in a rolled-back
transaction). Whether that happened in the failed run is unknown. The probe is now `UNIQUE (phone, customer_id)`: the same class for the
analyser (columns not led by `lineage_id`, not registered), and it cannot fail on data. No retry decorator is used, and the test is not marked a
known flake: with 0 failures in 65 runs there is no observed rate to record beyond the one original failure.

## Full suite, repeated

Five consecutive runs from a freshly seeded database, then one more after the last fix (`full_suite_runs.md`):

| Run | Result |
|---|---|
| 1, 2, 3, 5 | 867 passed |
| 4 | 1 failed, 866 passed: `test_reset_needs_a_confirmation_and_an_oversized_body_is_refused` (my new test) |
| after the fix | 867 passed; that test alone, 30 consecutive runs, 30 passed |

Run 4's failure was a defect in the page server's new POST route, not in enforcement: on a body over the limit the server answered 413 and closed
without reading the body, and the client sometimes saw `ConnectionAbortedError [WinError 10053]` instead of the response. The route now reads
and drops up to 1 MB before answering.

An earlier first attempt at the five runs failed once in `test_ingest_and_withdraw_grow_the_chain_and_it_stays_valid` (a fixed person handle
collided with an erasure pseudonym left by a previous run) and was then disturbed by a still-running loop; both were my own test's faults, fixed
(unique handle per run, cleanup), and the five runs restarted from a clean seed.
