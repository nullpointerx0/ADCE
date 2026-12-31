# S1: a per-statement clock in the read predicate, 2026-11-21

The question: replacing `clock_timestamp()` (volatile) with `statement_timestamp()` (stable within a statement) in every installed policy, does the planner stop looking consent up row by row and use a semi-join or a hash join? Harness: `python -m bench.s1_statement_time` (commit `0fa77aec3c4a`, branch `v2/s1-statement-time`). Nothing is installed: each arm runs in one transaction that always rolls back, as the bootstrap superuser; in the "statement" arm the installed policies are altered inside that transaction (`ALTER POLICY`), the verifier reads them there, and `SET LOCAL ROLE adce_app` runs the queries. Decision D7 is unchanged and `clock_timestamp()` remains installed.

Preliminary: one machine, one client, one run per arm. Median client-side milliseconds with min and max, no percentiles. The ratio is enforced over unenforced, measured in the same transaction.

## Result: no improvement

| Data | Query | clock: ratio | statement: ratio | consent lookups, both arms | SubPlans | semi or hash joins |
|---|---|---|---|---|---|---|
| default seed, 9,443 transactions, N = 20 | point | 1.06x | 1.04x | 3 | 1 | 0 |
| | range | 1.62x | 1.97x | 42 | 1 | 0 |
| | join | 4.09x | 3.66x | 13,078 | 3 | 0 |
| | full_count | 11.33x | 11.55x | 22,421 | 1 | 0 |
| large seed, 274,017 transactions, N = 15 | point | 0.93x | 1.24x | 3 | 1 | 0 |
| | range | 1.28x | 1.39x | 42 | 1 | 0 |
| | join | 20.13x | 18.86x | 636,230 | 3 | 0 |
| | full_count | 27.36x | 27.51x | 679,887 | 1 | 0 |

- **The plan did not change.** For all eight query and data combinations the plan has the same nodes and the consent lookup runs the same number of times in both arms: `EXISTS(SubPlan 1)` is still evaluated once per row read (9,443 loops of the lookup for the default seed's full count, 679,887 for the large seed's), an index-only scan on `consent_artefact_one_active_per_lineage` with the time conditions as a filter on it. No semi-join and no hash join appears (`plans/`). The only difference in the plan text is the function name in that filter.
- **The latency differences are not a result in either direction.** One run per arm; the min to max ranges of the two arms overlap for the join and the full count on both seeds (for example the large seed's join: 681.86 to 747.15 ms against 655.37 to 719.77 ms). The point and range ratios move by a few tenths on a sub-millisecond baseline.
- **These ratios are not comparable with 13.70x and 43.36x** (`bench.run`, `bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`, `2026-11-21_e3-overhead-large-data/`). This harness runs both arms in one transaction on one connection after `VACUUM ANALYZE`, and its "clock" arm gives 11.33x and 27.36x for the aggregate on the same seeds. Why the two harnesses differ is not established. Compare the arms within this experiment only.
- **The verifier rejects the changed predicate.** Under `clock_timestamp()` all 28 clauses are FAITHFUL; under `statement_timestamp()` all 28 are OVER_PERMISSIVE (`20261121T112144Z-s1/summary.md`). `python -m adce.compiler.install` with `semantics.NOW` changed refuses to install (`install_refusal.txt`). The verifier does not model `statement_timestamp()` separately: it reads it, like `now()`, as the transaction's instant (`src/adce/verifier/encode.py`), earlier than the evaluation instant `t` the specification uses, so the changed policies admit a row for an artefact that expired in between. Adopting it would mean changing the specification, and the verifier, so that expiry is judged once per statement instead of at each row.
- **The full suite against the change:** with `semantics.NOW` changed in the code, 15 tests fail, 699 pass and 5 error (`suite_on_changed_predicate.txt`): the installed-text test, the health and verification counts, the compiler mutation tests M6, M10 and M17, and the verifier and semantics unit tests. The change was reverted; the suite passes on `main`.

What this does not show: why the planner keeps the SubPlan (not examined); any other predicate shape; whether another form of the lookup would change the plan (not tried, not claimed).

**A side effect of the install attempt, noted.** The refused installation is recorded as the most recent installation attempt, so the health counts read 0 verified policies until a successful install: two health tests failed on the working database until `make migrate` was run again (then 713 tests passed). The harness itself leaves nothing behind (`tests/integration/test_s1_rolls_back.py`); only the deliberate install attempt did. CI starts from a fresh database and is unaffected.
