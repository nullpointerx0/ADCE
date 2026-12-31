# Checks on main with both compose changes combined, 2026-11-22

Main at the merge commit `8166822` (`security/loopback-ports` fast-forwarded in first, then `tools/pgadmin` merged with a merge commit, no squash). CI was green on
`b5552cb` (run 44975661225) and on `8166822` (run 44975955801). This is the first time both compose changes run together.

## Port probe, pgAdmin started with `make pgadmin`, stack up

TCP connect with a 3 second limit from the development machine to each address of the machine.

| Address | 5432 | 27017 | 27018 | 8000 | 5050 |
|---|---|---|---|---|---|
| (private address) | closed | closed | closed | closed | closed |
| (private address) | closed | closed | closed | closed | closed |
| (private address) | closed | closed | closed | closed | closed |
| (private address) | closed | closed | closed | closed | closed |
| (private address) | closed | closed | closed | closed | closed |
| 127.0.0.1 | open | open | open | open | open |

`[::1]` was closed on all five: Docker now publishes the IPv4 loopback address only. Clients that resolve `localhost` to `::1` first fall back to `127.0.0.1`; the
demonstration, the tests and the scripts all passed. `docker compose --profile tools config` shows `host_ip: 127.0.0.1` on all five published ports.

## Runs on merged main (pgAdmin running when `make demo` started)

| Check | Result |
|---|---|
| `make demo` | exit 0, nine steps in 127 s; step 1 stopped the stack with `docker/stack_down.py -v`, which also removed the running pgAdmin container |
| test suite (step 1 of the demo) | 885 passed |
| `make smoke-http` | 11 of 11 checks passed against http://127.0.0.1:8000 |
| `make verify` | exit 0 (policies, mutations, audit chain, anchors, constraint channels sealed) |
| pgAdmin containers afterwards | none; the four stack containers up, each published on 127.0.0.1 only |
| `ruff check .` | clean |

Not repeated here: the pgAdmin API checks (both server entries connect, the README example), done on the `tools/pgadmin` branch before the merge.
