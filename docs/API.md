# API specification

FastAPI service. JSON over HTTP. No authentication in the reference implementation; artefact authenticity comes from the signature, not from the transport. State this limitation in the report rather than implying production readiness.

Base path: `/v1`

**Status, 2026-11-21: built** are `GET /v1/health`, `POST /v1/artefacts`, `POST /v1/artefacts/{artefactId}/withdraw`, `GET /v1/artefacts/{artefactId}`, `GET /v1/artefacts/{artefactId}/raw`, `POST /v1/audit/verify` and `GET /v1/audit/head` (M5; live in a container whose image was built after they were added, see README). Policy verification is built but runs at installation (`make migrate`) and from `make verify`, not over HTTP. Not built: the `/events`, `/v1/policies` and `/v1/lifecycle` endpoints, and the adapter directory `src/adce/ingest/adapters/`. Every other endpoint below is designed, not built; the milestone that builds each is named in its section or in `docs/ROADMAP_V2.md`. The adapter directory `src/adce/ingest/adapters/` does not exist yet either.

## 1. Artefact format (reference)

Modelled on the Account Aggregator consent artefact. The shape is read by the adapter in `src/adce/ingest/adapters/`, so the official Consent Manager format can be added as a second adapter without touching anything else.

**The document format, canonicalisation, signature and verification order are specified in `docs/SIGNING.md`, which supersedes the earlier description here.** In short: every document carries `docType` (`CONSENT_ARTEFACT` or `CONSENT_WITHDRAWAL`); the signature covers the whole document except `signature`, as `"adce-v1:" || docType || ":" || JCS(document)`; `signature` holds only `value`; the algorithm comes from the Consent Manager's registry entry, never from the document. The JSON Schemas are in `src/adce/ingest/schemas/`.

## 2. Endpoints

### POST /v1/artefacts

**Status: built (M2, 2026-11-21).** The 201 body is `{artefactId, status, sourceDocId, contentDigest, lineageId}`: there is no `compilation` field, because policies are generic per table and installed at deployment, so no per-artefact compilation is queued (the compile queue, FIXES.md item 8, is Tier 2). Rules beyond this table are in SIGNING.md section 6b.

Ingest a new or amended artefact.

**Body:** the artefact document above.

**Responses**

| Code | Meaning | Body |
|---|---|---|
| 201 | Ingested and queued for compilation | `{artefactId, status: "ACTIVE", compilation: "QUEUED", sourceDocId}` |
| 200 | Idempotent replay, identical content digest | `{artefactId, status, compilation, duplicate: true}` |
| 409 | Same artefact id, different content | `{error: "ARTEFACT_CONFLICT", existingDigest, receivedDigest}` |
| 422 | Signature invalid, unknown Consent Manager, unregistered purpose or category, or schema violation | `{error: "SIGNATURE_INVALID" \| "UNKNOWN_CM" \| "UNKNOWN_PURPOSE" \| "UNKNOWN_CATEGORY" \| "SCHEMA_INVALID", detail}` |
| 503 | Evidence store unavailable | `{error: "EVIDENCE_STORE_UNAVAILABLE"}` |

Nothing is written to PostgreSQL unless the signature verifies and the raw document is stored first.

### POST /v1/artefacts/{artefactId}/withdraw

**Status: built (M4, 2026-11-21).** `excludedAt` is `clock_timestamp()` read inside the withdrawal transaction just before it commits.

**Body:** signed withdrawal document.

**Responses**

| Code | Meaning |
|---|---|
| 202 | Withdrawal applied, erasure queued. Body: `{artefactId, status: "WITHDRAWN", excludedAt, erasureTaskId, dueAt}` |
| 404 | Unknown artefact |
| 409 | Artefact is not `ACTIVE` |
| 422 | Signature invalid, `WITHDRAWAL_ISSUER_MISMATCH`, or the signed `targetArtefactId` differs from the path's `artefactId` (`SCHEMA_INVALID`; gate decision G2-1, DECISIONS.md) |

`excludedAt` is the commit timestamp, and is the value the evaluation harness uses as the start of withdrawal-to-exclusion latency.

### GET /v1/artefacts/{artefactId}

Returns the projected state plus verification status. Never returns the personal data itself.

```json
{
  "artefactId": "...", "principalHandle": "priya@cm", "status": "ACTIVE",
  "consentStart": "...", "consentExpiry": "...", "dataLifeDays": 365,
  "purposes": ["LOAN_ASSESSMENT"], "categories": ["BANK_TRANSACTIONS"],
  "sourceDocId": "...", "contentDigest": "...",
  "policy": { "policyId": 42, "installed": true, "verification": "FAITHFUL", "checkedAt": "..." }
}
```

### GET /v1/artefacts/{artefactId}/raw

Returns the stored evidence document exactly as received, with its verification result. Content type `application/json`, body is the raw string, not a reparsed object.

### GET /v1/artefacts/{artefactId}/events

The audit entries for one artefact, oldest first, each with `prevHash` and `hash`.

### POST /v1/policies/compile

Force recompilation. Used by tests and the mutation harness.

**Body:** `{artefactId}` or `{all: true}`

**Response 200:** `{compiled: n, verified: n, failed: [{artefactId, outcome, counterexample}]}`

### GET /v1/policies/{policyId}/verification

```json
{
  "policyId": 42, "outcome": "FAITHFUL", "solverMs": 83,
  "counterexample": null, "predicateSql": "EXISTS (...)", "checkedAt": "..."
}
```

`outcome` is one of `FAITHFUL`, `OVER_PERMISSIVE` (the policy admits a row the artefact does not), `UNDER_PERMISSIVE` (the artefact permits a row the policy blocks), `UNKNOWN` (solver timeout).

`OVER_PERMISSIVE` is a security failure. `UNDER_PERMISSIVE` is a correctness failure but not a leak. Report them separately; do not collapse them into one pass or fail.

### POST /v1/audit/verify

Walk the hash chain.

**Response 200:** `{entriesChecked: n, valid: true, latestHash: "..."}`

**Response 200 on failure:** `{entriesChecked: n, valid: false, firstBadEventId: 118, reason, expectedHash, actualHash}` when an entry's stored hash does not match its contents, or `{..., expectedPrevHash, actualPrevHash, unreachedEntries}` when an entry does not link to the end of the valid chain (the entry after one whose hash was recomputed).

Returns 200 in both cases. A broken chain is a finding, not a server error.

**Anchors member (built; present only when the deployment is configured with the anchor store, `ANCHOR_READER_URI`).** The response also carries `anchors`: `{valid, anchored, anchorsChecked, rejectedAnchors, chain, entriesInChain, lastAnchor, entriesAfterLastAnchor}`, plus `failure` (`CHAIN_INVALID`, `CONFLICTING_ANCHORS`, `CHAIN_SHORTER_THAN_ANCHOR` or `ANCHOR_HASH_MISMATCH`), `firstFailingAnchor` and `reason` when `valid` is false; or `{status: "unavailable", detail}` if the store or key cannot be read. `anchored: false` means no anchor with a valid signature exists, so the chain is verified by itself only. The top-level members are unchanged.

**Withdrawal response (built; present only when anchoring is configured, `ANCHOR_WRITER_URI`).** `POST /v1/artefacts/{id}/withdraw` adds `auditAnchor` to its 202 body: `{status: "anchored", chainPosition, headHash, anchoredAt, reason}`, or `{status: "unavailable" | "refused" | "empty", detail}`. The anchor is written after the withdrawal commits and before the response; the withdrawal stands whatever the status.

### GET /v1/audit/head

`{latestEventId, latestHash, valid, generatedAt}`, computed by walking the chain as `adce_app`. This is the value that is anchored (signed, in the separate anchor store), because a hash chain does not detect truncation of the tail.

**Constraint errors (F2, built).** A stray integrity error (a unique, foreign-key or check violation) reaching the API becomes `409 {error: "CONSTRAINT_REFUSED", detail, sqlstate: "ZC001"}` with the same body for all three: no constraint name, key, table or detail (`src/adce/api/errors.py`). The API does not expose governed tables, so this is a backstop.

### POST /v1/audit/replay

**Built (F5).** Was this access authorised at that instant? Body: `{lineageId, purpose, category, at, asRole?}`, `at` integer epoch seconds or an ISO timestamp. **Response 200:** `{authorised, at, rowsVisibleThen, artefactId, statusThen, purposesThen, categoriesThen, note}`: the enforcement predicate, evaluated by the read-only `adce_auditor` role over the history at `at`, counted the lineage's rows in the governed table of that category; `artefactId` is the version in force then. With no rows left (erased) it cannot judge and says so. **403** `{error: "AS_OF_DENIED"}` when `asRole` is not `adce_auditor`, recorded as an `AS_OF_DENIED` event. **400** for a malformed body.

**Key destruction (F3, built).** When the API is configured with a key service (`KEY_SERVICE_URI`), a withdrawal's 202 body also carries `keyDestruction: {status: "destroyed" | "no key" | "unavailable", detail?}`: the lineage's key was marked destroyed in the withdrawal's transaction and is then deleted from the key store before the response. The withdrawal stands whatever the status; `make shred-reconcile` retries a deletion the store did not take. Without a key service the member is absent.

### POST /v1/lifecycle/run

Trigger the erasure and expiry sweep immediately instead of waiting for the schedule. Test and benchmark use only.

**Response 200:** `{expired: n, erasureTasksRun: n, rowsErased: n, durationMs: n}`

### GET /v1/health

`{status, postgres: "up", mongo: "up", pendingErasureTasks: n, verifiedPolicies: n, unverifiedPolicies: n, failedVerifications: n}`

**Built.** A policy is verified when an installed `policy_version` row with a FAITHFUL result holds exactly the text PostgreSQL now enforces; `failedVerifications` counts the policies refused in the most recent installation attempt.

## 3. The query path is not an API

Applications talk to PostgreSQL directly. That is the design: enforcement must apply to every access path, including ones this service knows nothing about.

The contract an application must honour:

```
BEGIN;
SET LOCAL app.purpose = 'LOAN_ASSESSMENT';
-- ordinary SQL
COMMIT;
```

`src/adce/db/session.py` provides a context manager that does this, and refuses to yield a connection when no purpose is supplied. The reference client is a convenience, not a security boundary: an application that connects without it still gets zero rows rather than unfiltered data.

## 4. Error model

```json
{ "error": "SIGNATURE_INVALID", "detail": "human readable", "traceId": "..." }
```

Error codes are stable strings, never free text, because tests assert on them.

| Code | HTTP |
|---|---|
| `SCHEMA_INVALID` | 422 |
| `SIGNATURE_INVALID` | 422 |
| `UNKNOWN_CM` | 422 |
| `ARTEFACT_CONFLICT` | 409 |
| `ARTEFACT_NOT_FOUND` | 404 |
| `INVALID_STATE_TRANSITION` | 409 |
| `EVIDENCE_STORE_UNAVAILABLE` | 503 |
| `WITHDRAWAL_ISSUER_MISMATCH` | 422 |
| `CROSS_ISSUER_SUPERSESSION` | 422 |
| `UNKNOWN_PURPOSE` | 422 |
| `UNKNOWN_CATEGORY` | 422 |
| `VERIFICATION_TIMEOUT` | 200 with `outcome: "UNKNOWN"` |

## 5. What the API deliberately does not expose

- No endpoint returns governed personal data. Reading it goes through SQL under RLS, so an API bypass cannot exist.
- No endpoint deletes an artefact. Artefacts are superseded or withdrawn; evidence is never removed.
- No endpoint edits an audit entry. Append only, enforced by grants as well as by the absence of a route.
