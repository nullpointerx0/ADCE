# Isolated container test — 2026-11-30

Tested the containerisation work based on `9ab1f34`, with the startup grace-period and Host/Origin changes in this commit. Docker Desktop on Windows; Compose project `adce_ctest`. An isolated checkout generated its own `.env` using `docker/setup.yml`; image-name overrides prevented replacing the working stack's image tags. Its named volumes were separate from the existing `dbms_proj_*` volumes. An additional fresh set named `adce_ctest_clean_*` was used for the second first-start attempt. No existing working-stack volumes were removed or modified. The local setup override, environment and credentials are not included in this evidence.

## First startup

- The initial `up -d --build` failed while the authenticated MongoDB health check exhausted retries during first initialization. MongoDB subsequently became healthy, and a second `up -d` succeeded.
- Added a 120-second startup grace period to the three database health checks. With a fresh set of test volumes, `up -d --build` completed in one invocation: the databases and API became healthy, `init` exited zero, and the demo service started. This is one successful fresh-start run, not a guarantee for slower hosts.
- Init reported 33 migrations, policies installed and proved on four tables, and the default seed. The test port was `127.0.0.1:8765`; API was `127.0.0.1:8000`.

## Live checks

On the fresh deployment, HTTP checks against the page server returned: `/api/state` `chainValid: true`; `/api/live/verifier?m=none` `faithful: true`; withdrawal returned read counts 20 before and 0 for the new transaction after withdrawal; `/api/live/audit` verified the chain; and a preview of `SELECT 1 AS one` returned `[["1"]]`. These exercise the endpoints behind the panels, not a visual browser inspection of the controls.

`docker compose ... exec -T demo-ui python demo/smoke_http.py` reported **11 of 11** against the isolated API, including signed ingestion, duplicate and tamper rejection, withdrawal, audit and anchors. It was run on both the initial and fresh volume sets.

## Stop and restart

On the first volume set, stopped and started only `adce_ctest`. Init reported existing Consent Manager and anchor keys, no pending migrations, installed policies retained, and an existing database not reseeded. SHA-256 fingerprints of the two Consent Manager public keys and the anchor public key were identical before and after. The modified data therefore survived the restart. Private key bytes and generated secrets were not recorded.

## Allowlist tests and limits

`pytest tests/integration/test_demo_dbtools.py -q -k 'host_and_origin_allowlists or allowlist_refuses_wildcards'`: 2 passed. The tests exercise allowed and refused Host and Origin values, independent exact matching, case normalization and wildcard rejection. The server now checks Origin separately from Host so adding a host does not implicitly authorize other schemes or origins on that host.

The Caddy/NetBird guide was not deployed or network-tested. Offline wheelhouse build, actual VPS migration and browser visual interaction were not verified by this run. The demo's known state-changing GET and lack of authentication/CSRF protections remain; see `docs/guides/SECURITY_DEMO.md`.

## pgAdmin follow-up

The user separately confirmed that the demo page worked in their browser. The generated environment now enables the `tools` profile, adds a pgAdmin email and generates a separate random pgAdmin password. The isolated `adce_ctest` environment was updated with its own values and `up -d` started pgAdmin on `127.0.0.1:5050`. An HTTP session logged in using those test-only values and the authenticated server-list endpoint returned both ADCE entries. This confirms the entries are listed, not that database sessions were opened through them. The test used a separate `adce_ctest_clean_pgadmindata` volume.
