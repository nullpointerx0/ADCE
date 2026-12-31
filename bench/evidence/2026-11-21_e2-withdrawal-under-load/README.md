# E2 under load and at several withdrawal rates, 2026-11-21

`python -m bench.e2_load` (defaults), run `20261121T073400Z-e2load`, commit `0b15d1a`, clean working tree at the start, seed 20261005, PostgreSQL 17.11, one machine (Windows 11, Docker Desktop, 24 logical CPUs). **Preliminary**: one run per cell, and N per cell is the withdrawal rate times 60 s. Medians with min and max; no percentiles. Every number below is copied from `20261121T073400Z-e2load/summary.md`, which the script generated from `raw/`.

Anchoring was not configured for this run (nor for the idle run); the anchor written before a withdrawal responds, when anchoring is on, is not in these times and is not measured.

## What each E2 run times, side by side

| | Idle run (S4, `python -m bench.run`) | Load run (`python -m bench.e2_load`) |
|---|---|---|
| L1 times | withdrawal commit to the first zero-row read by a poller that already holds an open connection and starts a new transaction per read, so connection setup is not in it | withdrawal commit to the first zero-row read on a new connection opened after the response, so connection setup is in it |
| L3a times | withdrawal commit to rows deleted and committed, with the erasure worker started straight after the response | the same end point, but the worker is started only after that first zero-row read, so L3a includes L1 |
| Load | none: one client, nothing else running | 0, 4 or 8 reader clients, a quarter of them long REPEATABLE READ readers |
| Withdrawal rate | one after another, back to back | 6, 30 or 120 per minute for 60 s |
| N | 39 warm runs and 1 cold run, one run | 6, 30 or 120 per cell, one run per cell |
| L1 median (min, max) | 0.0051 s (0.0013, 0.0082) | 0.0174 to 0.0234 s across the nine cells; the largest single value is 0.0498 s |
| L3a median (min, max) | 0.0297 s (0.0264, 0.0498) | 0.0484 to 0.0669 s across the nine cells; the largest single value is 0.1067 s |

The two are different measures. The load run's "idle" row (0 clients) is not the S4 idle run: it uses the load run's harness. Do not read one table as a re-measurement of the other. Part of the gap in L3a is not explained: L1's extra connection setup and L3a including L1 account for some of it, and the rest is not established.

## Design

- Load levels from a calibration (plain READ COMMITTED readers, reads per second at 1, 2, 4, 8, 16 and 32 clients: 436, 853, 1,643, 2,442, 2,361, 2,304): idle 0 clients, moderate 4 (the smallest count reaching 50% of the best throughput), saturated 8 (90%).
- A quarter of each level's clients are long readers: REPEATABLE READ transactions held for 2.0 s, reading repeatedly, then the next transaction. The rest open a new READ COMMITTED transaction per read. Readers read the transactions of the lineages being withdrawn.
- Withdrawals at 6, 30 and 120 per minute for 60 s each (N = 6, 30, 120), each through the real route in-process, with the erasure worker run for that task.
- Seconds on the database clock. L1 here is `excludedAt` to the first zero-row read of a new transaction opened after the HTTP response; L3a is `excludedAt` to the erasure task's completion, with the worker started after that first zero read.

## Results

| load | clients (long) | rate/min | N | L1 median (min, max) s | L3a median (min, max) s | withdrawals with stale reads | long-RR stale until, max s |
|---|---|---|---|---|---|---|---|
| idle | 0 | 6 | 6 | 0.0234 (0.0159, 0.0360) | 0.0617 (0.0469, 0.0720) | 0 of 6 | |
| idle | 0 | 30 | 30 | 0.0176 (0.0127, 0.0492) | 0.0629 (0.0411, 0.1035) | 0 of 30 | |
| idle | 0 | 120 | 120 | 0.0185 (0.0124, 0.0486) | 0.0631 (0.0397, 0.1067) | 0 of 120 | |
| moderate | 4 (1) | 6 | 6 | 0.0186 (0.0135, 0.0313) | 0.0501 (0.0428, 0.0591) | 6 of 6 | 1.0388 |
| moderate | 4 (1) | 30 | 30 | 0.0174 (0.0135, 0.0370) | 0.0484 (0.0429, 0.0667) | 30 of 30 | 1.0336 |
| moderate | 4 (1) | 120 | 120 | 0.0195 (0.0160, 0.0452) | 0.0530 (0.0473, 0.0965) | 102 of 120 | 1.9209 |
| saturated | 8 (2) | 6 | 6 | 0.0225 (0.0212, 0.0245) | 0.0669 (0.0608, 0.0696) | 6 of 6 | 1.0354 |
| saturated | 8 (2) | 30 | 30 | 0.0208 (0.0189, 0.0431) | 0.0643 (0.0562, 0.0928) | 30 of 30 | 1.0543 |
| saturated | 8 (2) | 120 | 120 | 0.0217 (0.0171, 0.0498) | 0.0628 (0.0514, 0.1017) | 107 of 120 | 1.9642 |

Reads per second from the load clients: 2,185 to 2,425 at moderate, 3,317 to 3,352 at saturated.

What the numbers say:

- **L1 did not move with load or rate.** Medians run from 0.0174 s to 0.0234 s across all nine cells, idle included; the largest single value is 0.0498 s.
- **L3a did not move with load or rate either**: medians 0.0484 s to 0.0669 s; the largest single value is 0.1067 s (idle, 120 per minute).
- **Old snapshots are the exposure, as in the idle run.** Where long REPEATABLE READ readers exist, every withdrawal at 6 and 30 per minute was followed by a read of its rows from a transaction opened before it (6 of 6, 30 of 30), and at 120 per minute 102 of 120 and 107 of 120. The latest such read came up to 1.9209 s (moderate) and 1.9642 s (saturated) after the commit, against a 2.0 s hold. A new READ COMMITTED transaction never does it; the 1 to 7 short-reader reads counted per cell are within 0.0055 s of `excludedAt` and fall in the gap between the instant it is read, inside the withdrawal transaction, and the commit.

## What looks worse, and what is not comparable

- **These L1 and L3a values are higher than the S4 idle run's** (`bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`, N = 39: L1 0.0051 s, L3a 0.0297 s) and are not comparable with it. The harnesses differ: S4 had a poller already holding an open connection, so its L1 excludes connection setup; here the first read after the response uses a new connection. And here the worker starts after that first zero read, so this L3a includes L1; S4 started the worker straight after the response. The difference in L3a is larger than L1 alone explains, and the rest is not established. Within this run, the cells compare with each other.
- With one run per cell, the 6-per-minute cells (N = 6) are small, and differences of a few milliseconds between cells are within the spread.

Not measured: other long-reader fractions or hold times, a query workload heavier than a lineage's own rows, repetitions of a cell, and the cache comparison under load.
