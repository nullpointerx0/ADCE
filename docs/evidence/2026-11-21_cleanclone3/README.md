# Final clean-clone check, 2026-11-21 (all v2 features decided)

`make demo` run from a fresh clone of `main` at `7aa4c7e` (F1, F2, F3 and F5 built, F4 cut, claim audit applied; CI green on that commit), cloned from GitHub into `C:\My_projects_1\DBMS_proj_cleancheck3` with its own virtual environment and compose project `adce_cleancheck3`.

## Safeguards

- The working stack was stopped with `docker compose down` (no `-v`); its volumes `dbms_proj_pgdata`, `dbms_proj_mongodata` and `dbms_proj_anchordata` were kept and still existed afterwards. The demo page server was stopped for the run.
- `docker compose config` in the clone showed `adce_cleancheck3_pgdata`, `adce_cleancheck3_mongodata`, `adce_cleancheck3_anchordata`.
- 24 GB free (15 GB required). No `PG_*`, `MONGO_*`, `ADCE_*`, `ANCHOR_*`, `KEY_*`, `COMPOSE_*`, `FENCE_*` or `AUDITOR_*` variable in the shell, and no `.env` in the clone.
- Afterwards the clone's own `docker compose down -v` removed only the three `adce_cleancheck3_*` volumes; only that folder was deleted and its image `adce_cleancheck3-api:latest` removed.

## What was run (`run.log`, container and trace lines removed)

| Step | Exit | Time |
|---|---|---|
| `python -m venv .venv`, `make install` | 0 | 4 s, 22 s (pip cache warm) |
| `make keys` (Consent Manager keys and the anchor signing key) | 0 | 1 s |
| `make api-image-offline` (the clone has no wheelhouse of its own; the working clone's was copied in) | 0 | 7 s |
| `docker compose up -d --no-build --wait` | 0 | 7 s |
| `make demo`, nine steps | 0 | 129 s; step 1: `808 passed, 1 warning` |
| `make smoke-http` | 0 | 11 of 11 checks, including the withdrawal's anchor |
| `make verify` | 0 | 32 of 32 clauses FAITHFUL, 20 of 20 mutations detected, audit chain and anchors verified, `make seal-check` clean |

**Deviation from `make up`, stated:** `make up` builds the API image from the plain Dockerfile, which fails on this machine because pip inside the build cannot reach PyPI, so the image was built with `make api-image-offline` and the stack started with `--no-build`. `make up` on a machine whose build container can reach PyPI is not tested here.

**Missing from the repository:** nothing. `git status` in the clone was clean afterwards (generated and git-ignored: `seed/keys/`, `seed/anchor_keys/`, the copied `wheelhouse/`).

## The working stack afterwards

`docker compose up -d --no-build --wait`; `make seed` (206 principals, 207 artefacts, 9,443 transactions, 224 audit events, 16 pending erasure tasks); `python -m adce.lifecycle.fence_worker provision`; `make smoke-http` 11 of 11; then `make seed` again to remove the smoke test's rows.
