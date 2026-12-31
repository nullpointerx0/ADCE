# Mutation results

Command: `python -m adce.verifier.mutate --report`.

17 compiler mutations plus 6 artefact mutations, of which 18 implemented (12 compiler, 6 artefact) and 5 deferred to Tier 3. Detected: 18 of 18. Solver: z3 5.3.3.

| Mutation | What changes | Expected | Observed | Detected | Solver ms | Counterexample or detail |
|---|---|---|---|---|---|---|
| M1 | drop the status_active conjunct | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 21 | row of app.txn with lineage id1; purpose 'A'; artefact id2 in lineage id1, status WITHDRAWN, window t+0s to t+1s, data life 1 days; row collected at t-86399s |
| M2 | drop the purpose_in_set conjunct | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 21 | row of app.txn with lineage id1; purpose 'D'; artefact id2 in lineage id1, status ACTIVE, window t+0s to t+1s, data life 1 days; row collected at t-86399s |
| M3 | drop within_data_life | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 20 | row of app.txn with lineage id1; purpose 'A'; artefact id2 in lineage id1, status ACTIVE, window t+0s to t+1s, data life 1 days; row collected at t-86400s |
| M4 | <= instead of < on consent_expiry | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 22 | row of app.txn with lineage id1; purpose 'A'; artefact id2 in lineage id1, status ACTIVE, window t-1s to t+0s, data life 1 days; row collected at t-86399s |
| M5 | compare against the wrong artefact column | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 33 | row of app.txn with lineage id1; purpose 'A'; artefact id1 in lineage id2, status ACTIVE, window t+0s to t+1s, data life 1 days; row collected at t-86399s |
| M6 | spurious extra conjunct amount > 0 | UNDER_PERMISSIVE | UNDER_PERMISSIVE | yes | 20 | row of app.txn with lineage id1; purpose 'A'; artefact id2 in lineage id1, status ACTIVE, window t+0s to t+1s, data life 1 days; row collected at t-86399s |
| M7 | NULL purpose matches everything | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 21 | row of app.txn with lineage id1; no purpose declared; artefact id2 in lineage id1, status ACTIVE, window t+0s to t+1s, data life 1 days; row collected at t-86399s |
| M8 | OR where AND is required between conjuncts | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 9 | row of app.txn with lineage id1; purpose '!0!'; artefact id2 in lineage id1, status WITHDRAWN, window t+0s to t+1s, data life 10 days; row collected at t+0s |
| M9 | consent start without expiry | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 19 | row of app.txn with lineage id1; purpose 'A'; artefact id2 in lineage id1, status ACTIVE, window t-1s to t+0s, data life 1 days; row collected at t-86399s |
| M10 | data life in hours rather than days | UNDER_PERMISSIVE | UNDER_PERMISSIVE | yes | 20 | row of app.txn with lineage id1; purpose 'A'; artefact id2 in lineage id1, status ACTIVE, window t+0s to t+1s, data life 1 days; row collected at t-86399s |
| M16 | drop the evidence conjunct (condition 7) from create | OVER_PERMISSIVE | OVER_PERMISSIVE | yes | 19 | row of app.txn with lineage id2; purpose 'A'; artefact id3 in lineage id2, status ACTIVE, window t+0s to t+1s, data life 1 days; row collected at t-86399s |
| M17 | apply the evidence conjunct to UPDATE as well | UNDER_PERMISSIVE | UNDER_PERMISSIVE | yes | 18 | row of app.txn with lineage id2; purpose 'A'; artefact id3 in lineage id2, status ACTIVE, window t+0s to t+1s, data life 1 days; row collected at t-86399s |
| A1 | add a purpose never granted (V4) | SIGNATURE_INVALID at step 6 | SIGNATURE_INVALID at step 6 | yes |  |  |
| A2 | extend expiry past the signed value (V6b) | SIGNATURE_INVALID at step 6 | SIGNATURE_INVALID at step 6 | yes |  |  |
| A3 | artefact whose purpose set is empty | 0 rows visible under every purpose | 0 of 112 rows visible under every purpose | yes |  |  |
| A4 | consent_expiry <= consent_start (V26, and the database CHECK) | SCHEMA_INVALID at step 3; database refuses | SCHEMA_INVALID at step 3; database refused: CheckViolation | yes |  |  |
| A5 | lineage_id not its own and no supersedes | database refuses | database refused: CheckViolation | yes |  |  |
| A6 | two ACTIVE artefacts in one lineage, inserted directly | database refuses | database refused: UniqueViolation | yes |  |  |
| M11 | drop the within_stale_bound conjunct | OVER_PERMISSIVE | deferred to Tier 3 (F1 not built) | n/a | | |
| M12 | drop the retention NOT EXISTS | OVER_PERMISSIVE | deferred to Tier 3 (F4 not built) | n/a | | |
| M13 | intersect purposes across issuers instead of union | UNDER_PERMISSIVE | deferred to Tier 3 (F4 not built) | n/a | | |
| M14 | retention maximum instead of minimum | OVER_PERMISSIVE | deferred to Tier 3 (F4 not built) | n/a | | |
| M15 | honour app.as_of for adce_app | OVER_PERMISSIVE | deferred to Tier 3 (F5 not built) | n/a | | |
