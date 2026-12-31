# M3 remainder: A4, A5, B1 to B9, plan verification, pool reset hook (2026-11-21)

| Test | Claim it backs |
|---|---|
| `test_a4_pool.py` (control and A4) | Invariant 4: a purpose cannot outlive its request on a pooled connection. `app_pool` resets with `DISCARD ALL`; a plain pool leaks a purpose set with `SET` |
| A5, two tests | Invariant 1 and the core claim: each statement is judged under the purpose in force when it runs, including a cursor's fetches |
| B1, B3, B4 (five forms), B6, B7, B8 | The core claim, "the database enforces consent": every read form is filtered like the direct read |
| B2, two tests | Invariants 2 and 3: a view owned by the table owner is still filtered (forced RLS); `security_invoker` applies the reader's policies; no view over a governed table exists |
| B9, with its detection test | No materialised view over a governed table exists (a snapshot would bypass later withdrawals) |
| `test_plan.py`, with its detection test | The read-overhead explanation: one index-only lookup of the lineage index per row, 0 heap fetches |

Files:

- `passing_as_adce_app.txt`: 21 passed on the default seed.
- `failing_first_without_rls.txt`: the same tests with `PG_APP_DSN` pointed at the superuser, for whom row-level security does not apply: 13 failed, 8 passed. The 8 that pass: B2's view test (it switches to `adce_app` itself); B2's and B9's catalogue checks and B9's detection test (they read the catalogue, not rows); B8 (it compares read forms with each other); the A4 control (it expects the leak); A5's cursor case fetched under LOAN_ASSESSMENT (its expected count is the full lineage either way); and the plan test's detection case (it runs as `adce_app` through `SET ROLE`).
