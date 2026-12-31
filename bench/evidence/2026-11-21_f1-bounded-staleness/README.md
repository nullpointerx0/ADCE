# F1, bounded staleness: evidence, 2026-11-21

Feature F1 (FEATURES_V2.md): mechanism 1, a staleness conjunct in every `adce_app` policy (a transaction older than its declared bound reads no governed rows); mechanism 2, the fence worker (`adce_fence`, outside the data path) that ends `adce_app` sessions whose snapshot predates a withdrawal. Branch `v2/f1-staleness`. Design decisions, the three answers given at gate G2 and the limits: `docs/DECISIONS.md` D9.

## What was checked

| Check | Result |
|---|---|
| Attack tests F1.1 to F1.8, written first and failing first, plus the access-path and limit tests | 31 pass (`f1_tests_pytest_v.txt`); the whole suite 751 pass |
| Verifier on all policies, with the conjunct in the policy and in the independent specification | 28 of 28 clauses FAITHFUL (`python -m adce.verifier.verify`), 24 policies installed |
| Mutation M11, drop `within_stale_bound` | detected, OVER_PERMISSIVE (`python -m adce.verifier.mutate`: 19 of 19 detected) |
| `make smoke-http` against the running container | 11 of 11 |
| Demo panel `#stale` (`?run=stale`), the demo page tests | the panel runs through the page server; 6 page tests pass |

## Measurements

Harness `python -m bench.f1`. Default seed run `20261121T125516Z-f1`: commit `b2226309906e`, clean working tree, seed 20261005, 9,443 transactions, PostgreSQL 17.11 (Debian 17.11-1.pgdg12+2), N = 10 per exposure and fence cell, 20 repetitions per overhead query after 3 warm-up runs. Preliminary: one machine, one run of each cell, medians with min and max, no percentiles.

**Baseline.** The `v1-baseline` tag (2026-11-02) predates signed ingestion, the harness and the large seed, so it cannot produce this seed or run these measurements. Gate G2 (2026-11-21) chose: the baseline arm is the current predicate without the F1 conjunct, in the same harness on the same seed. Its stale-reader behaviour is D2's, the behaviour of `v1-baseline`. Nothing is installed by the harness; the baseline arm alters the policies inside a transaction that always rolls back (`tests/integration` and `bench/f1.py`).

### Exposure after a withdrawal (mechanism 1 only)

A REPEATABLE READ reader as `adce_app` takes its snapshot of a lineage's rows; the lineage is withdrawn from another connection; the reader keeps re-reading for 3.5 s, every 0.05 s.

| Arm | declared bound | longest time after the commit that a read still returned rows, s | N |
|---|---|---|---|
| baseline | none (baseline predicate) | 3.495 (3.451, 3.500) | 10 |
| bounded 1 s | 1 | 0.942 (0.937, 0.946) | 10 |
| bounded 2 s | 2 | 1.959 (1.931, 1.984) | 10 |

The baseline reader was still served the rows at the end of its whole hold: the window is unbounded, and 3.5 s is only how long the harness held it. With a bound the last read with rows comes a little before the bound (the bound is on the transaction's age, and the withdrawal came some tens of milliseconds into it), and every read after it returned 0 rows. This bounds what a session reads, not the sessions: a session can declare a longer bound (`tests/adversarial/test_f1_staleness.py::test_f1_a_session_can_raise_its_own_bound_the_stated_limit`).

### The fence worker (`terminate`)

Per withdrawal the harness leaves open two idle REPEATABLE READ sessions that read the withdrawn lineage, one that read another lineage, one that only took a snapshot, and opens three more after the withdrawal. These counts are the session mix the harness builds; they are not rates in a workload.

| Variant | sessions fenced per withdrawal | of all fenced, read the withdrawn lineage | fresh sessions fenced (false positives) |
|---|---|---|---|
| no older open writer | 4 (min 4, max 4) | 20 of 40 (50%) | 0 of 30 |
| an older open writer holds xmin back | 7 (min 7, max 7) | 20 of 70 (29%) | 30 of 30 |

Every snapshot-holding `adce_app` session older than the withdrawal was fenced, whether or not it had read the withdrawn lineage (4 of 4 per withdrawal): the worker cannot tell what a session read, only how old its snapshot is, so half of what it ended here had not touched the lineage. A session that began after the withdrawal was not fenced (0 of 30) unless an older transaction with an xid was open, which holds every later snapshot's xmin back: then all of them were (30 of 30). The share that read the withdrawn lineage comes from the harness's own client logs; `consent.processing_log` is not written by anything.

### Read overhead of the conjunct

The E3 queries as `adce_app` against the unenforced query, baseline predicate and F1 predicate, in one rolled-back transaction per arm (the S1 method). The sessions declare a 86,400 s bound so the long transaction is not ended (the point query is a guard against timing the zero-row path). The consent lookup ran the same number of times in both arms in every query (`results.json`).

| Data and run | query | baseline enforced ms | F1 enforced ms | change | baseline ratio | F1 ratio |
|---|---|---|---|---|---|---|
| default seed, first arm baseline | join | 11.68 | 12.12 | +3.8 % | 3.90x | 4.46x |
| default seed, first arm baseline | full_count | 16.51 | 19.11 | +15.8 % | 13.29x | 15.95x |
| large seed, baseline first | join | 705.67 | 609.93 | -13.6 % | 21.34x | 18.49x |
| large seed, baseline first | full_count | 568.02 | 623.26 | +9.7 % | 28.33x | 30.74x |
| large seed, F1 first | join | 695.42 | 602.70 | -13.3 % | 21.15x | 18.26x |
| large seed, F1 first | full_count | 571.37 | 618.76 | +8.3 % | 28.07x | 30.17x |
| large seed, baseline first, again | join | 694.96 | 605.17 | -12.9 % | 21.19x | 16.73x |
| large seed, baseline first, again | full_count | 565.76 | 623.90 | +10.3 % | 28.04x | 29.86x |

- **The aggregate over every transaction costs about 8 to 10 % more with the conjunct on the large seed** in all three large runs, in either arm order (it is evaluated, volatile, for every row read), and 7 to 16 % in the default seed's two runs (this clean run and an earlier run at `84534aee5125`, `bench/results/20261121T124209Z-f1`, 16.99 against 18.26 ms).
- **The three-table join was faster with the conjunct, by 13 to 14 %, on the large seed, in all three runs and in either arm order.** That is the opposite of what an added conjunct should do and it is not explained: the consent lookup runs the same number of times (636,230) in both arms, the plans have the same nodes, and the customer scan node took 171 ms in the baseline plan against 67 ms in the F1 plan for the same loops (`plans/`). No claim is made that F1 speeds a join. On the default seed the join was 3.9x against 4.5x in the clean run and 4.05x against 4.03x in the earlier one.
- Whether the cost of the aggregate matters is the same question as the Scaling limitation: the cost is per row read.

## What F1 does not do (the stated limits, also in README, OVERVIEW and DECISIONS D9)

- A session can raise its own bound (`app.max_stale_seconds`); mechanism 1 alone does not bound a hostile one. Mechanism 2 does not depend on the session, but only while the worker runs (`make fence-watch`; nothing in the stack starts it).
- The default action, `cancel`, does nothing to a session idle in a transaction, the commonest stale reader (tested); `terminate` ends it.
- The worker ends sessions that are stale only because an older transaction holds the oldest snapshot back (false positives, measured above).
- A long analytic transaction, a READ COMMITTED one included (the age is the transaction's, not the snapshot's), stops returning governed rows once it is older than its bound. Those transactions need a larger declared bound.
- Supersession and expiry do not fence; a withdrawal does. `pg_signal_backend` is a powerful grant: a compromised `adce_fence` could end any non-superuser session.
- The measurements are one run of each cell on one machine, and the exposure, fence and overhead numbers carry no confidence interval.

Some of the large-seed runs show a dirty working tree in `meta.json`; the difference from the commit was documentation only (DECISIONS D9, the demo README and RUNSHEET), and the harness option `--first` was committed in `e505787`.
