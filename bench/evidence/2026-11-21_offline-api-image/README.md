# API image built offline, smoke test over HTTP

Commit `1147e59` (clean working tree), 2026-11-21T11:02Z.

`make wheelhouse` then `make api-image-offline` (the plain `docker compose build api` had failed twice: pip in the build could not reach PyPI). Wheels: 31 files, 52M; the same versions as the previous container (`pip freeze` compared by name and version; the one extra file is tzdata, not imported by the application).

`make smoke-http` against the container built from that commit:

```
PASS  GET /v1/health is 200 with every policy verified  (200 {'status': 'ok', 'postgres': 'up', 'mongo': 'up',
PASS  POST /v1/artefacts, signed: 201  (201 {'artefactId': '5f3c4cbd-842d-47dd-b49b-50ebd2e9d113', 'status': '
PASS  GET /v1/artefacts/{id}/raw returns the exact bytes sent, byte for byte  (200, 965 bytes back, 965 sent)
PASS  POST the same bytes again: 200 duplicate  (200 {'artefactId': '5f3c4cbd-842d-47dd-b49b-50ebd2e9d113', 's
PASS  POST a tampered copy: 422 SIGNATURE_INVALID, not stored  (422 {'error': 'SIGNATURE_INVALID', 'detail': '
PASS  POST /v1/artefacts/{id}/withdraw: 202  (202 {'artefactId': '5f3c4cbd-842d-47dd-b49b-50ebd2e9d113', 'stat
PASS  after the withdrawal the lineage has no ACTIVE artefact  (0 active)
PASS  POST /v1/audit/verify: 200, valid, every event checked  (200 {'entriesChecked': 226, 'valid': True, 'lat
PASS  GET /v1/audit/head: 200, equal to the head the trigger recorded  (200 {'latestEventId': 431, 'latestHash
9 of 9 checks passed against http://127.0.0.1:8000
```
