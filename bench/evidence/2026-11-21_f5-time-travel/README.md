# F5, authorisation time travel: evidence, 2026-11-21

Feature F5 (FEATURES_V2.md): a bitemporal history of artefact state kept by triggers (migrations 029 to 031), a read-only role `adce_auditor` whose read policy is the enforcement predicate evaluated over that history at an instant declared in `app.as_of`, a replay endpoint, and mutation M15. Branch `v2/f5-time-travel`. Choices, the two gate answers (G2, 2026-11-21) and the limits: `docs/DECISIONS.md` D11.

## What was checked

| Check | Result |
|---|---|
| Attack tests F5.1 to F5.8 and the access, trigger and role tests, written first | 19 pass (`f5_tests_pytest_v.txt`); the whole suite 793 pass |
| Verifier on all policies, including the four new auditor policies, against an independent specification of the auditor's property | 32 of 32 clauses FAITHFUL, 28 policies installed |
| Mutation M15, `adce_app`'s read policy replaced by the auditor's (an as-of branch for `adce_app`) | detected, OVERPERMISSIVE (20 of 20 mutations detected) |
| History completeness F5.7: 200 random instants against states the harness recorded independently | exact match every time (instants within 150 ms of a change are not asked about) |
| `adce_app` setting `app.as_of` (F5.2) | no effect: zero rows both before and after a 1970 instant, and its policy text has no as-of branch |
| Replay verdicts both ways (F5.6), and an `AS_OF_DENIED` event for a non-auditor request over HTTP | pass |
| `make smoke-http` | 11 of 11 |
| Demo panel `#asof` (`?run=asof`) | runs through the page server; the page tests pass |

## Measurements

Harness `python -m bench.f5`, run `20261121T140412Z-f5`: commit `0610f19739a5`, clean working tree, freshly loaded default seed (9,443 transactions), seed 20261005, PostgreSQL 17.11 (Debian 17.11-1.pgdg12+2). Baseline: main before F5 (the `v1-baseline` tag cannot run this harness; gate G2, 2026-11-21). Preliminary: one machine, one run of each cell, medians with min and max.

### Write amplification and its cost

15 interleaved repetitions of 200 artefacts, each with 2 purposes and 3 categories, in transactions that roll back, history triggers enabled against disabled.

- History rows written per artefact: 6 when it is ingested (1 artefact row, 2 purpose rows, 3 category rows), 1 when it is withdrawn (the open version is closed and a new one opened).
- Inserting the artefacts, purposes and categories: 0.3874 s without history (min 0.3626, max 0.4285), 0.4164 s with (1.07 times).
- Withdrawing them (one UPDATE): 0.0068 s without, 0.0132 s with (1.95 times). The absolute cost is a few tens of microseconds per artefact.

### Storage (E4), on the loaded seed

Bytes are `pg_total_relation_size`, tables with their indexes.

| History table | rows | bytes | shadowed table | rows | bytes |
|---|---|---|---|---|---|
| consent_artefact_history | 224 | 3,629,056 | consent_artefact | 207 | 6,389,760 |
| artefact_purpose_history | 397 | 1,695,744 | artefact_purpose | 397 | 1,622,016 |
| artefact_category_history | 726 | 2,662,400 | artefact_category | 726 | 2,514,944 |

The history holds one more row than its table for each artefact that has changed state (17 of 207 here); it grows with artefact churn, which a withdrawal-heavy workload makes visible.

### The common path is unchanged

`adce_app`'s read, create and erasable policy text, rendered at this commit and at tag `v2.0-f2` (the last commit before F5), for 4 governed tables: byte-identical. The E3 query plans as `adce_app` with `app.as_of` unset and set to 1: point identical, range identical, join identical, full_count identical; none mentions a history table.

### Reading the past

The E3 queries as `adce_auditor` at `app.as_of` = now, against `adce_app`, in one rolled-back transaction each; both see the same rows.

| Query | adce_app ms | adce_auditor ms (min, max) | auditor over app |
|---|---|---|---|
| point | 0.55 | 0.57 (0.45, 1.44) | 1.04x |
| range | 0.97 | 1.11 (1.02, 1.68) | 1.15x |
| join | 14.56 | 18.04 (16.41, 20.60) | 1.24x |
| full_count | 27.68 | 34.41 (32.90, 39.88) | 1.24x |

## What F5 does not do (also in README, OVERVIEW and DECISIONS D11)

- **The history starts at migration 030.** An artefact that had already left ACTIVE then has one version, dated from the migration, so an earlier instant finds none and is refused, never guessed. An artefact that was ACTIVE is back-dated to its ingestion.
- **`sys_from` is the trigger's clock, taken just before the transaction commits.** An instant within that sliver of a change (milliseconds, or longer for a long transaction) can show the new state before it was visible. Instants are whole epoch seconds.
- **Erased rows cannot be judged.** The replay asks the policy about rows that still exist; with none left it reports 0 and says it cannot say.
- **Setting `app.as_of` as `adce_app` is not logged.** PostgreSQL has no hook on SET of a custom setting; the setting is inert for `adce_app` (its policies have no as-of branch, and the verifier proves that: M15). A replay request made as another role over the API is refused with 403 and recorded as `AS_OF_DENIED`.
- **`app.as_of` is epoch seconds**, because the verifier models time as integers; a client or the replay endpoint converts an ISO timestamp. An auditor with no instant, or no purpose, sees nothing.
- **A recorded query shape is not what is replayed:** nothing writes `consent.processing_log`, so the replay request carries the shape (lineage, purpose, category, instant).
- **The proof covers the auditor's predicate against its specification, not the history.** That the history equals the past state is the triggers' property, shown by test (F5.7) and not by SMT.
- One run of each cell on one machine; no confidence intervals.
