# Evaluation: v1 against v2

Extends EVALUATION.md rather than replacing it. E1 to E5 still run, on both arms. This document adds the arm definitions, the five feature-specific experiments, and the rules that keep the comparison honest.

## 1. Arms

| Arm | Tag | Contents |
|---|---|---|
| v1 | `v1-baseline` | The original nine documents' system with the FIXES.md items applied. No features |
| v2 | `v2-features` | v1 plus F1, F2, F5, and F3 and F4 if they survive the cut |

Both arms are built from the same repository at different tags. Not two repositories, and not a feature flag inside one build, because a flag means the v1 arm is running v2 code with branches taken, and the overhead of the branches themselves then sits inside the baseline.

Where a feature changes the schema (F3's column types, F4's `principal_id`), the arms have different schemas and therefore different seeds. The seed generator takes the arm as a parameter and derives from the same recorded seed value, so the two seeds contain the same principals, artefacts and transactions with the same identifiers, and only the schema differs. Assert that: a test comparing row counts and a digest over the common columns across the two arms.

## 2. Rules that keep it honest

1. **Same hardware, same session, interleaved.** Run v1 and v2 arms alternately within one measurement session rather than all of one then all of the other, so thermal drift and background load do not land on one arm.
2. **At least 5 repetitions, median and interquartile range.** Never a mean alone, and never a single run.
3. **Record everything:** PostgreSQL version, extension versions, image digest, seed value, `max_stale_seconds`, `fence_action`, isolation level, hardware, and the git commit of each arm. Into `bench/results/<timestamp>/manifest.json`.
4. **v2 is expected to be slower.** State the expectation before running, so a slower result reads as confirmation rather than as a problem to explain away. A v2 arm that is *faster* on reads is a signal that a conjunct is missing, not good news; investigate before reporting.
5. **No number appears in the documentation that was not produced by `make bench`.** Already NFR3; it matters more here because there are now two arms to confuse.
6. **A feature that was cut is reported as cut,** with the reason and the date, not silently omitted from the comparison table.
7. **Every arm runs `VACUUM ANALYZE` after seeding and before measuring,** over the consent and governed tables, and `manifest.json` records that it ran, when, and on which tables. Without it the policy's artefact lookup may or may not be index-only depending on whether autovacuum happened to run, which silently mixes cold and warm numbers across arms.
8. **`make migrate` must not be running under the pre-M6 verification bypass when numbers are recorded.** Every install under `--pre-m6-unverified` logs a WARNING (DECISIONS.md D8); the harness fails the run if that line appears in the setup log of a measured arm, and the manifest records the verification state of every installed policy.

## 3. The comparison table, which is the headline result

One row per property. The point of the table is that the left column is empty or unbounded for v1 in five places, and that the right column has a cost attached.

| Property | v1 | v2 | Cost of the v2 answer |
|---|---|---|---|
| Stale-read window under long transactions | Unbounded (E2b) | Bounded by `max_stale_seconds`, measured | Read latency delta (E3), plus long transactions over governed tables failing beyond the bound |
| Constraint-channel oracle success rate | Measured, expect high (F2.1) | Measured, expect at chance for classes 1 and 2 | Write latency delta (E3b), index width (E4), semantic change on rescoped constraints |
| Time to unrecoverable after withdrawal | Backup retention period | Immediate at key destruction | Read overhead on designated columns (E3), breaking migration, KEK in the application process |
| Correct visibility under multi-issuer consent | Undefined | Defined by R1 to R6, tested | Solver time and `UNKNOWN` rate (E5), anti-join in the read plan (E3) |
| Retrospective authorisation answer | Reconstructed by hand | Answered by the predicate | Write amplification on artefact changes (E4) |

"Undefined" in the fourth row is the accurate word for v1, and it is better than inventing a wrong-answer rate. If a number is wanted, report the share of multi-issuer fixtures where v1's single-lineage predicate gives an answer that differs from v2's resolved answer, and call it a divergence rate rather than an error rate, since v1 has no specification to be wrong against.

## 4. New experiments

### E2b. Stale-read window (F1)

The experiment the baseline cannot run, and the one to lead with.

Workload: a population of long-running REPEATABLE READ readers over governed tables, with a withdrawal stream at a configurable rate. For each withdrawal, measure the interval from commit to the last moment any session returned a row of the withdrawn lineage.

| Factor | Levels |
|---|---|
| Isolation | READ COMMITTED, REPEATABLE READ |
| Share of long transactions | 0%, 5%, 25% |
| Long-transaction duration | 10s, 60s, 600s |
| `max_stale_seconds` (v2 only) | 1, 5, 30, and unset for the v1-equivalent |
| `fence_action` (v2 only) | off, cancel, terminate |

Report: distribution of the exposure window per cell, not just the maximum, because the tail is the interesting part. Expect v1's window under REPEATABLE READ with 600s transactions to be approximately the transaction duration, which is the result that justifies the feature.

Also report the fence worker's false-positive rate: sessions actioned per withdrawal, and the share of those that had actually touched the withdrawn lineage, from `processing_log`. A high false-positive rate is a real cost of the feature and belongs in the table.

### E3b. Write-path overhead (F2, and F3 if kept)

v1's E3 covers read overhead only. Sealing moves constraint checks into deferred triggers, which is a write-path cost, so the measurement has to exist.

Workload: inserts and updates on governed tables at four batch sizes (1, 10, 100, 1000 rows per transaction), across v1, v2 with sealing, and v2 with sealing plus encryption if F3 survives. Report per-row latency and commit latency separately, because deferred triggers move cost to commit and a per-row average hides that.

### E6. Constraint oracle (F2)

An attacker role holding a purpose that authorises nothing attempts to determine whether a hidden row holds a given value, through a unique constraint, through a foreign key, and through a class 3 sealed constraint. 1000 trials each, half with the value present and half absent.

Report: success rate with a confidence interval, per channel, per arm. At chance is 50%; report the actual figure rather than claiming the channel is closed. The class 3 channel will not be at chance, by design, and reporting it as one bit per attempt with a rate limit as the mitigation is the honest result.

### E7. Time to unrecoverable (F3)

For v1, this is the backup retention period, which is a configuration value and not a measurement; report it as such rather than dressing it up. For v2, take a base backup, withdraw, destroy the key, restore the backup into a separate instance, and attempt decryption. Report the time from withdrawal commit to the moment no restored copy yields plaintext, and the fact that copies taken before destruction are covered while copies taken before the key existed are not.

### E8. Resolution divergence (F4)

Fixtures with two Consent Managers issuing overlapping artefacts. For each fixture, compare v1's single-lineage answer against v2's resolved answer, per purpose, per row. Report the divergence rate and classify each divergence by which rule caused it (R1 union, R2 retention minimum, R3 lineage-scoped withdrawal). R2 divergences are the ones that represent a retention breach in v1, and they are worth separating out.

### E9. Replay accuracy (F5)

For 500 recorded `processing_log` entries spanning grants, supersessions and withdrawals, compare the predicate's as-of verdict against a verdict reconstructed independently by the test harness from the audit log. Report exact-match rate and every mismatch individually, since a mismatch is a trigger-correctness bug and not a statistic.

## 5. Changes to the existing experiments

- **E3** gains two arms per the above, and must now record plans for both v1 and v2 so the plan difference is visible.
- **E3 reports per-row policy evaluations alongside latency.** From `EXPLAIN (ANALYZE, BUFFERS)`, record the loop count of the policy subplan and of each lookup inside it, per query type. A full scan of `app.txn` under one purpose evaluated the policy once per row (9,401 loops on the seed of 2026-11-01; the current seed has 9,396 rows of `app.txn`, and E3 re-measures the count), which is where the read cost comes from; a latency figure without that count does not explain itself.
- **E3's read overhead is a lower bound, and the report says so.** With a current visibility map the policy's artefact lookup is an index-only scan with zero heap fetches (`consent_artefact_one_active_per_lineage` carries every column the predicate reads). That is a best case: under continuous write load the visibility map falls behind, the same lookup incurs heap fetches, and the overhead rises. State this before anyone asks, and record heap fetches per lookup next to the latency. The F1 conjunct makes `clock_timestamp()` appear in the predicate, which is `VOLATILE`; confirm in the plan what that cost.
- **E4** gains the lineage column and index, the history tables, the key table, and the wider sealed indexes. Report storage per component, not one total, because one total hides which feature is expensive.
- **E5** gains mutations M11 to M15 and must report solver time and `UNKNOWN` count per arm. If F4's two-quantifier predicate pushes `UNKNOWN` above a few percent, that is a reportable finding about the cost of expressiveness and should be presented as one rather than tuned away silently.
- **E2** keeps its simulated cache arm per DECISIONS.md D6, now with the simulation label in every caption and axis.

## 6. Figures to produce

Five, and no more, because a results section with fifteen figures reads as padding.

1. Exposure-window distribution, v1 against v2, by isolation level and long-transaction share. This is the paper's main figure.
2. Read-latency overhead by query type, v1 against v2, with the per-feature contribution stacked.
3. Oracle success rate by channel and arm, with confidence intervals.
4. Mutation detection and solver time, v1's M1 to M10 against v2's M1 to M15.
5. Storage overhead by component.

All generated from `bench/results/<timestamp>/` by a committed script, never redrawn by hand.

## 7. What a negative result looks like, and what to do with it

Write this down before running, so the decision is not made under pressure.

- **F1's read overhead exceeds roughly 25%.** Report it. The feature is still correct and the trade is the finding. Do not drop the conjunct to improve the number.
- **F2's class 1 rescoping breaks application semantics on more constraints than expected.** Move them to class 3 and report how many had to be, because that ratio is the honest measure of how sealable a real schema is.
- **F4 pushes `UNKNOWN` high.** Report the rate and the predicate complexity that caused it. This is a result about SMT-based policy verification scaling, which is worth more than a clean table.
- **F3 is cut.** The backup limitation returns to PRD section 7 as an explicit out-of-scope item, with crypto-shredding named as the known technique and Scope et al. cited. That is a perfectly respectable position.
- **A feature turns out to be unnecessary** because the baseline already handles the case. Say so and remove it. A feature removed for a stated reason is a better result than a feature kept to fill a table.
