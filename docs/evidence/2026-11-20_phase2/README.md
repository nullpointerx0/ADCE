# Evidence: Phase 2 (M6 verifier), 2026-11-20

Recorded on the author's machine (Windows 11, Docker Desktop), working tree of branch `tier1/phase2-verifier` before its commit, against the database seeded from seed 20261005.

| File | Command | What it shows |
|---|---|---|
| `verify.txt` | `python -m adce.verifier.verify` | 28 effective clauses (7 per governed table) FAITHFUL; solver time per clause and 159 ms in total; z3 5.3.3 |
| `verify.json` | `python -m adce.verifier.verify --json` | The same, machine-readable |
| `install.txt` | `make migrate` | The installer proves the 24 policies before committing: `verified 24 policies FAITHFUL with z3 5.3.3 (167 ms of solver time)` |
| `2026-11-20_mutations.md`, `.json` | `python -m adce.verifier.mutate --report` | 17 compiler plus 6 artefact mutations; 18 implemented, 18 detected, 5 deferred to Tier 3; one counterexample per detected compiler mutation |
| `health.json` | `curl -s localhost:8000/v1/health` (API image rebuilt with z3) | `verifiedPolicies: 24`, `unverifiedPolicies: 0`, `failedVerifications: 0` |
| `test_summary.txt` | `make test` after a clean rebuild | The full suite on this phase's code |

Solver times are single runs on one machine, recorded for orientation; they are not benchmark results.
