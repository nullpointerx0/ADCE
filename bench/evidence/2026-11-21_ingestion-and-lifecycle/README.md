# Evidence: sprint step S3 (M2 ingestion, FIXES item 12, M4 lifecycle), 2026-11-21

Recorded on the author's machine (Windows 11, Docker Desktop, images not rebuilt), branch `tier1/phase3-ingest`, seed 20261005.

| File | Command | What it shows |
|---|---|---|
| `rebuild.txt` | `make reset`, `docker compose up -d --no-build --wait`, `make migrate`, `make seed` | 25 migrations applied to empty volumes; 24 policies proven FAITHFUL; 207 artefacts and 16 withdrawals signed and posted through ingestion in-process; seed fingerprint `23e5968b...bfa1c83` |
| `evidence_counts.txt` | `mongosh` and `psql` counts after the seed | 223 raw documents in MongoDB (207 artefacts, 16 withdrawals), 0 rejections; all 207 artefacts carry their evidence id; 224 chained audit events; 16 pending erasure tasks |
| `health_container.json` | `curl -s localhost:8000/v1/health` | 24 verified policies, 0 unverified, 0 failed, 16 pending erasure tasks |
| `unclosed_graph.sql`, `.txt` | `psql < unclosed_graph.sql` | Gate decision G2-4: on the current seed no child row has an uncovered parent (0, 0, 0), because the seed draws category sets closed over the foreign keys. The figures 71, 8 and 3,520 recorded earlier belong to an older seed and are not reproduced; the erasure-order test builds its own unclosed graph |
| `test_summary.txt` | `make test` | `520 passed, 1 warning`; 198 unit, 191 adversarial, 131 integration |
