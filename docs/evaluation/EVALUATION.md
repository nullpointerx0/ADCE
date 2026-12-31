# Evaluation

Five experiments. E2 is the one that is not in the prior work, so it gets the most care.

**Status, 2026-11-21: E2 and E3 have a first, preliminary run; E1 has a generated matrix; E4 and E5's repetitions have a first run.** The harness is `bench/` (`make bench`, which runs `python -m bench.run --config bench/config.json` and reloads the seed when it finishes). Each section below carries its own status line.

**Rules for every experiment**
- Fixed seed, recorded. Exact versions of PostgreSQL, MongoDB and Python recorded with every result.
- Warm and cold cache reported separately, never averaged together.
- At least 5 repetitions. Report median and interquartile range, not just a mean.
- No target numbers decided in advance. Whatever comes out is the result.
- Results written by the harness to `bench/results/<timestamp>/`, never typed by hand into a document.

## E1: Correctness under adversarial access

**Status: built, 2026-11-21** (`bench/evidence/2026-11-21_e1-attack-matrix/matrix.md`, `make e1`). 120 cells: eight read attacks (A1, A2, A3, A6, B1, B4, B7, D7) by three roles by the five fixture states, each cell one query against one fixture's lineage with expected and observed row counts recorded by the test itself and the matrix generated from the junit report at commit `52200a8`. 120 of 120 cells passed: `adce_app` saw rows only where the artefact covers the purpose (active and superseded under LOAN_ASSESSMENT), `adce_owner` saw nothing under any purpose (forced RLS, no policy for the owner), and the superuser saw every row in every cell, the documented limitation. Not in the matrix: the write attacks (group D9 to D11), the lifecycle role, and attacks that are not a row count (A5b, C3 to C6), which are covered by the adversarial suite rather than this table.

**Question:** can enforcement be bypassed?

**Method:** run the full attack catalogue in `docs/evaluation/TESTING.md` across three roles (`adce_app`, `adce_owner`, superuser) and five artefact states (active, withdrawn, expired, past data life, superseded).

**Reported as:** a matrix of attack by role by state, each cell blocked or leaked, with minimal reproductions for leaks. Superuser rows are expected to leak and are marked as a documented limitation.

**Why it comes first:** performance results for a system that leaks are worthless.

## E2: The withdrawal path (the contribution)

**Status: preliminary run, 2026-11-21, and a run under load the same day** (`bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/20261121T004809Z/summary.md`; under load: `bench/evidence/2026-11-21_e2-withdrawal-under-load/`, `python -m bench.e2_load`, commit `0b15d1a`, nine cells of idle, 4 and 8 clients by 6, 30 and 120 withdrawals per minute, N = 6 to 120, a quarter of the clients long REPEATABLE READ readers: L1 median 0.0174 to 0.0234 s and L3a median 0.0484 to 0.0669 s in every cell, so neither moved with load or rate; old snapshots still read the rows, in 102 to 107 of 120 withdrawals at 120 per minute; its values are higher than the idle run's and not comparable with them, see its README). Measured in the first run: L1, L2, L3a, a READ COMMITTED transaction open across the withdrawal, and a stale REPEATABLE READ reader, over 40 runs (1 cold, 39 warm) at one client and idle load, seed 20261005, PostgreSQL 17.11. Warm, N = 39, median (min, max): L1 0.0051 s (0.0013, 0.0082), L2 0.0457 s (0.0272, 0.0685), L3a 0.0297 s (0.0264, 0.0498). Percentiles are not reported at this N. The stale REPEATABLE READ reader saw the rows for its whole 2.0 s hold in 39 of 39 warm runs, and kept seeing them after the erasure committed, so L3a holds only for transactions starting after the commit (DECISIONS.md G2-11, amended). Not measured: load levels, the fraction of long transactions as a variable, withdrawal-rate sweeps, and L3b (deliberately: the erasure role cannot run VACUUM). The comparison arm is SIMULATED (`bench/sim/cache_sim.py`) from the measured read rate, worst case for the cache, rather than replayed from a trace, because the poller's trace stops shortly after exclusion.

**The idle run and the load run are different measures.** The idle run's L1 starts a new transaction on a connection the poller already holds and starts the erasure worker straight after the response; the load run's L1 uses a new connection (setup included) and starts the worker after the first zero-row read, so its L3a includes L1. Their numbers are not comparable, and part of the L3a gap between them is not explained. Side by side: `bench/evidence/2026-11-21_e2-withdrawal-under-load/README.md`.

Every E2 run so far was made without anchoring configured (the benchmark processes do not set ANCHOR_WRITER_URI), so the withdrawal path it times does not include the anchor written before the response when anchoring is on. That added cost is not measured.

**Question:** how long after a withdrawal arrives do queries stop returning the data, and how long until it is physically erased, under load?

Existing work measures the read path, meaning the cost of policy checks during queries. This measures the write path.

**Three latencies, defined precisely:**

| Metric | From | To |
|---|---|---|
| L1 exclusion latency | withdrawal transaction commit | first query that returns zero rows for the affected data |
| L2 visibility window | withdrawal request received by the API | the same point as L1 |
| L3 erasure latency | withdrawal commit | the erasure task completing and the rows no longer existing |

L1 is expected to be near zero by design, since the predicate reads status per query. **Measure it anyway**, because the interesting result is where it is not zero: long-running transactions under REPEATABLE READ hold a snapshot predating the withdrawal.

**Load levels:** idle, moderate, saturated. Define each by concurrent query clients, chosen after a short calibration run rather than guessed.

**Concurrency variable:** fraction of clients holding transactions open longer than the withdrawal interval. This is what produces the non-zero tail in L1, and is the finding most worth reporting.

**Isolation levels:** run at READ COMMITTED and REPEATABLE READ. The difference is a genuine result about what "immediate" means in an MVCC database.

**Withdrawal rates:** a sweep, for example 1, 10 and 100 withdrawals per minute, against a steady query workload.

**Reported as:** latency distributions per load level and isolation level, plus the tail analysis explaining every case where L1 exceeded one query interval.

**Comparison arm (simulated):** what a caching enforcement approach, modelled on Sieve's policy caching, would have returned. It is an external trace simulator (`bench/sim/cache_sim.py`, DECISIONS.md D6), never a cache in the enforcement path: the harness records the event trace, and the simulator replays it under a configurable TTL and reports stale reads and their duration. Nothing under `src/adce/` imports it. Every figure and table from it carries the word "simulated" in its caption and axis label. (Reworded 2026-11-20 per FIXES.md item 9; the earlier wording put the simulated cache in the enforcement path, which D6 rejected.)

## E3: Query overhead

**Status: preliminary run, 2026-11-21** (`bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/20261121T004809Z/summary.md`). Arms 1 (the superuser, to which RLS does not apply, standing in for no RLS) and 2 only, at the seed's one data size, N = 50 warm repetitions per cell after `VACUUM ANALYZE`, client-side latency plus one `EXPLAIN (ANALYZE, BUFFERS)` per cell. Median ratio ADCE over baseline: point 1.00x, range 1.69x, three-table join 4.22x, full aggregate **13.70x**. The cause is in the plans: the policy's artefact lookup is an index-only scan with 0 heap fetches, run once per row read, so its cost grows with the rows a query touches (1 lookup for the point query, 9,443 for the full aggregate). The 13.70x figure is stated as a limitation (OVERVIEW.md section 16, item 12).

**Second data size, 2026-11-21** (`bench/evidence/2026-11-21_e3-overhead-large-data/20261121T060943Z/summary.md`): the same harness on the large seed (`bench.run --only e3 --dataset large`; 274,017 transactions, large seed 20261122 on the default seed, commit `71cdc4f`, N = 50 per cell, preliminary). Ratios: point 1.12x, range 1.73x, three-table join **20.03x** (200,466 consent lookups), full aggregate **43.36x** (274,017 lookups; 576 ms enforced against 13 ms). The overhead of whole-table reads grows with the data, as the per-row lookup predicts; it is worse, not better, at the larger size. Not measured: arm 4, cold cache, sizes beyond these two.

**Arm 3, 2026-11-21** (`bench/evidence/2026-11-21_e4-e5-storage-and-repetitions/`, `python -m bench.e3_arm3`, default seed, N = 20): with every policy-supporting index on the consent tables dropped inside a rolled-back transaction, the three-table join took 11.64x and the full aggregate 13.09x as long as arm 2 timed the same way; the point lookup 1.12x. The expected shape holds: the indexes are what keep the per-row lookup cheap.

**Question:** what does enforcement cost on the read path, and where does the cost come from?

**Arms:**
1. Baseline: no RLS, no tags.
2. ADCE: forced RLS with the generated policy.
3. ADCE without policy-supporting indexes, to demonstrate that indexing is what makes it viable.
4. Optional: per-artefact specialised policies rather than the generic policy. **CUT** (2026-11-21, unless time remains at the very end): an alternative design the claim does not depend on.

**Workload:** point lookups, range scans, joins across two and three governed tables, and aggregates. Report per query type; a single average hides the interesting variation.

**Scale:** at least three data sizes, with the number of artefacts varied independently of row count, because the policy predicate cost depends on artefact cardinality.

**Capture:** `EXPLAIN (ANALYZE, BUFFERS)` for every query type in every arm, stored with the results. The plans are the explanation, not decoration.

**Expected shape, to be confirmed or refuted:** arm 3 degrades sharply because the predicate forces repeated scans of the consent tables. If it does not, that is a more interesting result and must be investigated rather than dropped.

## S1: a per-statement clock in the read predicate (scaling experiment)

**Status: measured, 2026-11-21, a negative result** (`bench/evidence/2026-11-21_s1-statement-clock/`, `python -m bench.s1_statement_time`, commit `0fa77aec3c4a`). Replacing `clock_timestamp()` with `statement_timestamp()` in every installed policy did not change the plan on either seed: the consent lookup still runs once per row read (the default seed's full count 22,421 times in both arms, the large seed's 679,887), with no semi-join or hash join; the latency differences (11.33x against 11.55x for the default seed's aggregate, 27.36x against 27.51x for the large seed's) are within the spread of one run per arm. The verifier calls all 28 clauses of the changed policies OVER_PERMISSIVE, because it reads `statement_timestamp()` as the transaction's instant and the specification judges expiry at each row's evaluation instant; the installer refuses it; with the change in the code the suite has 15 failures. Decision D7 is unchanged. If it were adopted, expiry would be judged per statement rather than per row mid-statement, which needs a specification and verifier change. Not adopted: at gate G2 on 2026-11-21 the decision was to keep `clock_timestamp()`. The ratios of this harness (one transaction, both arms) are not comparable with the 13.70x and 43.36x of `bench.run`; why they differ is not established.

## F1: bounded staleness (measured 2026-11-21)

**Status: built and measured, preliminary** (`bench/evidence/2026-11-21_f1-bounded-staleness/`, `python -m bench.f1`, commit `b2226309906e` for the default seed; one machine, one run of each cell, N = 10 per exposure and fence cell). The baseline arm is the current predicate without the F1 conjunct in the same harness on the same seed (the `v1-baseline` tag cannot run this harness; gate G2).

- **Exposure.** A REPEATABLE READ reader was still served the withdrawn rows 3.495 s after the commit with the baseline predicate (the whole of its 3.5 s hold: the window is unbounded). With a declared bound of 1 s the last read that returned rows came 0.942 s after the commit (min 0.937, max 0.946), and with 2 s, 1.959 s (1.931, 1.984); every read after that returned 0 rows. This bounds what a session reads, not the session: a session can declare a longer bound.
- **The fence worker.** Per withdrawal it ended every snapshot-holding `adce_app` session older than the withdrawal, 4 of 4 in the harness's mix, of which half had not read the withdrawn lineage (it cannot tell what a session read, only how old its snapshot is). Sessions that began after the withdrawal were not ended (0 of 30), unless an older transaction with an xid was open and held xmin back: then all of them were (30 of 30), false positives. These counts come from the session mix the harness builds, not from a workload.
- **Read overhead of the conjunct.** The aggregate over every transaction was 8 to 10 % slower on the large seed in all three runs, in either arm order, and 7 to 16 % (1 to 3 ms) on the default seed in two runs. The three-table join was 13 to 14 % *faster* with the conjunct on the large seed in all three runs, in either arm order; not explained, and no claim is made that F1 speeds a join. The consent lookup ran the same number of times in both arms.
- **What it does not do.** A session can raise its own bound; the worker bounds sessions only while it runs and its default action, cancel, does nothing to a session idle in a transaction; it ends sessions that are stale only because an older transaction holds the oldest snapshot back; a long analytic transaction, READ COMMITTED included, stops returning governed rows once it is older than its bound. Decision D9 in `docs/DECISIONS.md` gives the design and the three choices made at the gate.

## F2: constraint channel sealing (measured 2026-11-21)

**Status: built and measured, preliminary** (`bench/evidence/2026-11-21_f2-constraint-sealing/`, `python -m bench.f2`, commit `2899e29a3656`, default seed, one machine, one run of each cell). The v1 arm is the schema before migration 028, rebuilt inside a rolled-back transaction from the undo SQL the planner registered (the `v1-baseline` tag cannot run this harness; gate G2).

- **Oracle success.** An attacker as `adce_app`, with its purpose declared and one lineage of its own, learned the outcome of 10 labelled probes and classified 100 more per kind, half aimed at a hidden row and half at nothing. Accuracy 1.00 in the v1 schema, 0.50 (a coin) in the sealed schema, for each of: a primary key by INSERT, a primary key by ON CONFLICT DO NOTHING, a foreign key by INSERT, a foreign key by UPDATE. For the delete direction (a parent with children the session cannot read) the accuracy is 1.00 in both: the residual one bit, not closed. The sealed outcomes are identical for a hidden row and for nothing: a privilege error for both primary-key probes, the native foreign-key error for both foreign-key probes.
- **Write path (E3b).** Inserting 1,000 transaction rows as `adce_app` took a median 0.0429 s in the v1 schema and 0.0590 s sealed (1.38 times); a single insert 0.525 ms against 0.565 ms (1.08 times); 15 interleaved repetitions each, min and max in the evidence. A first version of the reference check, with dynamic SQL, made the batch 8 times slower; each key now has a generated function with static SQL.
- **Storage (E4).** Sealing adds no index and no column to a governed table: the primary keys stay, the foreign keys stay, and the checks are functions and triggers. It adds one small table, `consent.sealed_constraint`.
- **What it does not do.** Deleting a parent still says whether it has children the session cannot read (one bit per attempt, no rate limit built); no global unique constraint exists in this schema, so the class 3 constraint trigger designed in FEATURES_V2 is not built; the normalised error is a layer in the supported access path, while a client that sends SQL on its own connection sees PostgreSQL's native errors; timing is out of scope; the reference check does not ask sessions row security does not apply to. Decision D10 gives the choices, including a composite-key first draft that broke a supported scenario.

## F5: authorisation time travel (measured 2026-11-21)

**Status: built and measured, preliminary** (`bench/evidence/2026-11-21_f5-time-travel/`, `python -m bench.f5`, commit `0610f19739a5`, freshly loaded default seed, one machine, one run of each cell). Baseline: main before F5 (the `v1-baseline` tag cannot run this harness; gate G2).

- **Write amplification.** 6 history rows per artefact of the benchmark's shape (1 artefact, 2 purposes, 3 categories) when ingested, 1 when withdrawn. Inserting 200 such artefacts took a median 0.3874 s without the history triggers and 0.4164 s with (1.07 times); withdrawing them 0.0068 s against 0.0132 s (1.95 times, a few tens of microseconds per artefact).
- **Storage (E4).** The history tables hold one more row than their table for each artefact that has changed state (224 against 207 artefact rows on the seed), 3.6 MB against 6.4 MB for `consent_artefact_history` against `consent_artefact`, tables with their indexes. It grows with artefact churn.
- **The common path.** `adce_app`'s read, create and erasable policy text is byte-identical to the text at tag `v2.0-f2` for all four governed tables, and the E3 query plans with `app.as_of` unset and set are identical and mention no history table.
- **Reading the past.** The E3 queries as `adce_auditor` at `app.as_of` = now cost 1.04 to 1.24 times `adce_app`'s (point 1.04, range 1.15, join 1.24, full count 1.24), with the same rows.
- **Correctness.** F5.7: for 200 random instants the state read from the history equals the state the harness recorded independently; the verifier proves the auditor's four policies faithful (32 of 32 clauses), and M15 is detected.
- **What it does not do.** What it does not do: the history starts at migration 030 (an artefact that had already left ACTIVE has no earlier version, so an earlier instant is refused); `sys_from` is the trigger's clock just before commit, so an instant within that sliver of a change can show the new state early, and instants are whole epoch seconds; rows that have been erased cannot be judged; setting `app.as_of` as `adce_app` is not logged (PostgreSQL has no hook on SET), it is inert, and only a replay request made as another role is recorded; a recorded query shape is not what is replayed, because nothing writes `consent.processing_log`; the proof covers the auditor's predicate against its specification, not the history, which the triggers' tests cover.

## F3: crypto-shredding (measured 2026-11-21)

**Status: built and measured, preliminary** (`bench/evidence/2026-11-21_f3-crypto-shredding/`, `python -m bench.f3`, commit `6419d0999f38`, one machine, one run of each cell). Baseline: the plain read of a text column in the same harness (the `v1-baseline` tag cannot run it; gate G2).

- **F3.7, read cost per row** (1,000 rows of one lineage as `adce_app` under a purpose): plain read 5.5 us; encrypted read with the key cached 482.3 us (88 times); with the key fetched from the store for every row 28696.2 us (5251 times); encrypting a value 973.4 us. The cost is round trips (the destroyed-flag check per decrypt; a new key-store connection per uncached row), not AES.
- **F3.3.** A copy of everything PostgreSQL holds about the lineage, taken before the withdrawal, is ciphertext and metadata; after the withdrawal the key store no longer has the key; the copy with the KEK decrypts nothing. A copy of the key store taken before the withdrawal does decrypt, and that is tested as the stated limit.
- **What it does not do.** What it does not do: a copy of the key store taken before a withdrawal still decrypts (the guarantee is about destruction onward, not retroactive); the deployment key (KEK) is in the application process, and a KMS or HSM, the production answer, is not built; losing the KEK makes every designated column unreadable; decryption is in the application, not in a SQL function, so the database cannot be asked to decrypt; the designated column cannot be filtered or indexed; only a withdrawal destroys a key (expiry and the data-life sweep delete rows, not keys); and the seed does not populate the column.

## E4: Storage overhead

**Status: measured at two data sizes, 2026-11-21** (`bench/evidence/2026-11-21_e4-e5-storage-and-repetitions/`, `python -m bench.e4`). On `app.txn` the consent tag columns and the indexes that include them are 49.8% of the table's bytes on the default seed and 49.6% on the large seed (an upper bound: some of those indexes also serve the foreign keys); MongoDB evidence is 1,247 and 1,237 bytes per document; the audit log 739,057 bytes per thousand events at 7,881 events. The literature comparison is not done.

**Question:** what do consent tagging and consent state cost in space?

**Measured:** bytes for the `artefact_id` column and its index per governed table, bytes for the consent schema, bytes for the audit log per thousand events, and MongoDB evidence size per artefact.

**Comparison:** against the space-efficient purpose metadata approaches in the literature (Purpose Filter, DBSec 2025), as a discussion point. Do not claim a head-to-head benchmark unless you actually implement theirs.

## E5: Verifier effectiveness

**Status: partly done (2026-11-20).** The mutation table with expected outcome, observed outcome, detection and solver time per mutation exists (`bench/evidence/2026-11-20_policy-verification/2026-11-20_mutations.md`, from `python -m adce.verifier.mutate --report`): 18 implemented, 18 detected, 0 `UNKNOWN` at the 30 second timeout; M11 (F1) and M15 (F5) were added on 2026-11-21 and are detected (20 of 20, `python -m adce.verifier.mutate`). Repetitions, and verification time as a function of predicate complexity, were run on 2026-11-21 (`bench/evidence/2026-11-21_e4-e5-storage-and-repetitions/`, `python -m bench.e5`): N = 10, every compiler mutation detected in every run, median 8 to 31.5 ms; every installed clause FAITHFUL in every run, max 8 ms. A controlled sweep of predicate complexity is not done.

**Question:** does the verification catch faults, and what does it cost?

**Method:** the mutation sets in `docs/design/POLICY_COMPILER.md` section 7.

**Reported as:** a table of mutation, expected outcome, detected or missed, solver time, plus the count of `UNKNOWN` outcomes and the timeout used. Missed mutations are reported, not fixed and forgotten.

**Also report** verification time as a function of predicate complexity, since this bounds how elaborate a policy the approach can handle. **CUT** (2026-11-21, unless time remains at the very end): the repetitions and the mutation table are measured and carry the claim; the sweep is not.

## Reporting format

Each experiment writes:

```
bench/results/<timestamp>/
  meta.json          versions, seed, hardware, git commit
  raw/               per-run measurements, one row per observation
  summary.csv        aggregated
  plans/             EXPLAIN output
  figures/           generated plots
```

Nothing in the documentation is allowed to cite a number that is not traceable to a file in that directory.

## Threats to validity

- Single machine, synthetic data, modest scale. Results do not extrapolate to production systems without argument.
- The simulated Consent Manager is not a real one, so ingestion latency is not representative.
- Erasure does not cover backups or replicas, so "erased" means erased from the live database only.
- The superuser bypass means ADCE is a control against application error and ordinary access, not against a compromised administrator.
- The verifier proves properties of the predicate, not of PostgreSQL's RLS implementation.
