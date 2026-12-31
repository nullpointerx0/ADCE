# Clean-clone check, 2026-11-21

`make demo` run once from a fresh clone of `main` at `4116ffe` (tag `v1.0-s5`), cloned from GitHub into a separate folder, with its own virtual environment and its own compose project, so it could not touch the working stack or its volumes.

## What was run

```
docker compose down                          # the working stack; volumes kept
git clone --branch main <origin> DBMS_proj_cleancheck
export COMPOSE_PROJECT_NAME=adce_cleancheck  # volumes adce_cleancheck_pgdata, adce_cleancheck_mongodata
python -m venv .venv && . .venv/Scripts/activate
make install && make keys && make up && make demo
```

`docker compose config` showed the clone's volumes as `adce_cleancheck_pgdata` and `adce_cleancheck_mongodata`; the working stack's are `dbms_proj_pgdata` and `dbms_proj_mongodata`. No `.env` existed in the clone, and the shell exported no `PG_*`, `MONGO_*`, `ADCE_*` or pepper variable, so the run used only the repository's defaults. Free disk was 31 GB before and after.

## Result

`make_demo.log` (shell trace lines removed):

| Step | Exit | Time |
|---|---|---|
| `make install` | 0 | 7 min 33 s (slow network) |
| `make keys` | 0 | 1.2 s |
| `make up` | 0 | 11.3 s (layers from cache) |
| `make demo`, nine steps | 0 | 1 min 8 s |

Step 1 of `make demo` reports `522 passed, 1 warning`. Steps 2 to 9 ran to the end.

**Missing from the repository:** nothing. The only generated files were `seed/keys/` (by `make keys`, git-ignored by design); `git status` in the clone was clean afterwards.

**One side effect, noted:** the PostgreSQL image has a fixed tag (`adce-postgres:17.2`), so the clone's `make up` re-tagged it. The layers came from cache (same creation time); only compose's project label differs. After the working stack was brought back, `SELECT version()` still reported PostgreSQL 17.11.

## Afterwards

```
COMPOSE_PROJECT_NAME=adce_cleancheck docker compose down -v   # removed only adce_cleancheck_* volumes
rm -rf DBMS_proj_cleancheck; docker rmi adce_cleancheck-api:latest
docker compose up -d --no-build --wait                       # the working stack
make seed                                                    # the live panels had added synthetic rows
make smoke-http                                              # 7 of 7 checks passed
```

Counts after `make seed`: 206 principals, 207 artefacts, 206 customers, 417 accounts, 9,443 transactions, 51 loan applications, 224 audit events, 16 pending erasure tasks.
