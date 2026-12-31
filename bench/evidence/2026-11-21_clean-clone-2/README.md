# Second clean-clone check, 2026-11-21 (Tier 2 complete)

`make demo` run from a fresh clone of `main` at `afdecab` (the commit that carries the audit anchors, the offline image build and the CUT marks; CI green on that commit), cloned from GitHub into `C:\My_projects_1\DBMS_proj_cleancheck2`, with its own virtual environment and its own compose project `adce_cleancheck2`.

## Safeguards

- The working stack was stopped with `docker compose down` (no `-v`); its volumes `dbms_proj_pgdata`, `dbms_proj_mongodata` and `dbms_proj_anchordata` were kept, and still existed afterwards.
- `docker compose config` in the clone showed `adce_cleancheck2_pgdata`, `adce_cleancheck2_mongodata`, `adce_cleancheck2_anchordata`: no name in common with the working stack's.
- 27 GB free at the start (15 GB required). No `.env` in the clone and no `PG_*`, `MONGO_*`, `ADCE_*`, `ANCHOR_*` or `COMPOSE_*` variable in the shell.
- The demo page server was stopped for the run, so nothing else touched the ports.
- Afterwards: the clone's own `docker compose down -v` removed only the three `adce_cleancheck2_*` volumes (the output is in the session; the volume list showed the three `dbms_proj_*` volumes still present); only that folder was deleted, and its image `adce_cleancheck2-api:latest` removed.

## What was run (`run.log`, shell trace and container lines removed)

| Step | Exit | Time |
|---|---|---|
| `python -m venv .venv`, `make install` | 0 | 3 s, 26 s (pip cache warm) |
| `make keys` (Consent Manager keys and the anchor signing key) | 0 | 1 s |
| `make api-image-offline` (the clone has no wheelhouse of its own; the working clone's `wheelhouse/` was copied in) | 0 | 7 s |
| `docker compose up -d --no-build --wait` | 0 | 7 s |
| `make demo`, nine steps | 0 | 95 s |

Step 1 of `make demo` reports `711 passed, 1 warning`. Steps 2 to 9 ran to the end. `make smoke-http` in the clone: 11 of 11 checks passed (`smoke_http.txt`), including the withdrawal's anchor and the anchored verification.

**Deviation from `make up`, stated:** `make up` builds the API image from the plain Dockerfile, which fails on this machine because pip inside the build cannot reach PyPI, so the image was built with `make api-image-offline` and the stack started with `--no-build`. Everything after that is the documented `make demo` path. `make up` on a machine whose build container can reach PyPI is not tested here.

**Missing from the repository:** nothing. The files the run generated are `seed/keys/`, `seed/anchor_keys/` and the copied `wheelhouse/`, all git-ignored; `git status` in the clone was clean afterwards.

## The working stack afterwards

`docker compose up -d --no-build --wait`, `make seed` (206 principals, 207 artefacts, 206 customers, 417 accounts, 9,443 transactions, 51 loan applications, 224 audit events, 16 pending erasure tasks), `make smoke-http` (11 of 11), then `make seed` again to remove the smoke test's rows; `python -m adce.verifier.verify`: every clause FAITHFUL (28 clauses). The anchor store is emptied by the seed, as designed, so `python -m adce.audit.anchor verify` reports `anchored: false` until the next withdrawal or `make anchor`.
