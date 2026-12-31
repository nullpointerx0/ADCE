# Evidence: Phase 1, 2026-11-20

Recorded on `main` lineage at the Phase 1 branch `tier1/phase1-honesty`, with the Group 3 changes in the working tree, on the author's machine (Windows 11, Docker Desktop, images already built).

| File | Command | What it shows |
|---|---|---|
| `rebuild.txt` | `make reset`, `docker compose up -d --no-build --wait`, `make migrate`, `make seed` | 21 migrations applied to empty volumes; 24 unverified policies installed; seed row counts and fingerprint `ea5c136a...e0af2d4` |
| `test_summary.txt` | `make test` | `422 passed, 1 warning`; 174 unit, 185 adversarial, 63 integration |
| `health.json` | `curl -s localhost:8000/v1/health` | `unverifiedPolicies: 24`, since no verifier exists yet |
