# Signing specification

Normative. Once fixtures are signed under this specification it cannot change without invalidating every stored signature, so treat it as frozen from the moment the first fixture is generated. Supersedes API.md section 1's description of `signedFields`, which is removed from the format.

Decision basis: DECISIONS.md D3.

## 1. Document shape

Every document ingested by ADCE carries `docType`. Two values exist.

```json
{
  "docType": "CONSENT_ARTEFACT",
  "artefactId": "8f1c2b64-...",
  "version": 1,
  "consentManager": { "cmId": "0d4b...", "handle": "priya@cm" },
  "principal": { "handle": "priya@cm" },
  "fiduciary": { "fiduciaryId": "2a77..." },
  "purposes": [{ "code": "LOAN_ASSESSMENT", "text": "Assess a loan application" }],
  "categories": ["BANK_TRANSACTIONS"],
  "consentStart": "2026-10-05T00:00:00Z",
  "consentExpiry": "2027-10-05T00:00:00Z",
  "dataLifeDays": 365,
  "supersedes": null,
  "signature": { "value": "base64url..." }
}
```

```json
{
  "docType": "CONSENT_WITHDRAWAL",
  "withdrawalId": "11c0...",
  "targetArtefactId": "8f1c2b64-...",
  "consentManager": { "cmId": "0d4b...", "handle": "priya@cm" },
  "issuedAt": "2026-11-01T09:14:00Z",
  "signature": { "value": "base64url..." }
}
```

Changes from the previous format, each for a reason:

| Change | Reason |
|---|---|
| `signature.signedFields` removed | The signature covers the whole document by construction, so there is no list to shorten, reorder or lie about |
| `signature.alg` removed, and rejected if present | The document must not choose its own verification algorithm. The algorithm comes from the registry entry for `cmId`. Rejecting rather than ignoring makes a probe visible in the logs |
| `docType` added, inside the signed body | A consent artefact's signature is not a valid signature over any withdrawal, so a consent document cannot be replayed as a withdrawal |
| `action` removed | Replaced by `docType`, which is mandatory on every document rather than optional on some |
| Withdrawal is a distinct document with its own `withdrawalId` | Not "the same envelope", which was what made the replay possible |

## 2. Canonicalisation

The signing input is:

```
"adce-v1:" || docType || ":" || JCS(document minus the "signature" member)
```

as UTF-8 bytes.

`JCS` is RFC 8785, the JSON Canonicalization Scheme. It fixes member ordering (lexicographic by UTF-16 code unit), string escaping, and number serialisation. Do not write your own; use an implementation and test it against the RFC's own vectors before using it on anything else.

The `"adce-v1:" || docType || ":"` prefix is domain separation. Without it, two documents of different types that happened to canonicalise identically would share a signature, and more practically it makes the signature's meaning explicit in the bytes rather than implicit in the fields.

### Additional constraints JCS does not cover

| Rule | Reason |
|---|---|
| Timestamps are RFC 3339, UTC, suffix `Z`, second precision, no fractional part. `2026-10-05T00:00:00Z` | `2026-10-05T00:00:00.000Z` and `2026-10-05T00:00:00+00:00` are the same instant and different bytes. One encoding only |
| Absent means absent. An explicit `null` for any member is rejected with `SCHEMA_INVALID` | Otherwise the same logical document has two encodings |
| `supersedes` is either omitted or a UUID string. Never `null` | Same reason. This is the one place the previous example violated the rule |
| No members outside the schema. An unknown member is rejected, not ignored | An ignored member is a channel; a rejected one is not. This makes the format strict, which is correct for a signed document and means every extension needs a version bump |
| `version` is the artefact's own version counter, not the format version. Format version lives in the `adce-v1` prefix | They were conflated before |

## 3. Verification order

Strict, and tested in this order, because each step protects the next.

1. Parse as JSON. Failure: `SCHEMA_INVALID`, 422.
2. Reject if `signature.alg` is present. `SCHEMA_INVALID`, 422.
3. Validate against the schema for `docType`, including the no-unknown-members and no-explicit-null rules. Failure: `SCHEMA_INVALID`, 422.
4. Resolve `consentManager.cmId` in `consent.consent_manager`. Unknown: `UNKNOWN_CM`, 422.
5. Read `sig_alg` and `public_key_pem` from that registry row. Never from the document.
6. Recompute the signing input per section 2 and verify. Failure: `SIGNATURE_INVALID`, 422.
7. For `CONSENT_WITHDRAWAL`, check that the target artefact's `cmId` equals this document's `cmId`. Mismatch: `WITHDRAWAL_ISSUER_MISMATCH`, 422.
8. For an artefact with `supersedes`, check that the superseded artefact's `cmId` equals this document's `cmId`. Mismatch: `CROSS_ISSUER_SUPERSESSION`, 422.
9. Only now may anything be written. Store the raw bytes in MongoDB, then project in one PostgreSQL transaction.

Steps 1 to 8 write nothing to MongoDB or PostgreSQL. A rejected document is recorded only in `consent.cm_messages`, with the raw bytes and the rejection code, because the rejections are themselves evidence and because group F attacks assert on them.

## 4. Registry

`consent.consent_manager` gains:

```sql
ALTER TABLE consent.consent_manager
  ADD COLUMN sig_alg TEXT NOT NULL DEFAULT 'RS256'
    CHECK (sig_alg IN ('RS256', 'ES256')),
  ADD COLUMN key_valid_from TIMESTAMPTZ NOT NULL DEFAULT now(),
  ADD COLUMN key_valid_to   TIMESTAMPTZ;
```

Two algorithms are permitted so that algorithm selection is exercised by tests rather than being a single hardcoded path. `key_valid_from` and `key_valid_to` allow key rotation: verification uses the key valid at the document's `issuedAt` for withdrawals and `consentStart` for artefacts. A document signed with a key outside its validity window is `SIGNATURE_INVALID`, not a separate code, because distinguishing them tells an attacker which keys exist.

## 5. Key handling in the repository

The committed test private key `seed/keys/test_cm_private.pem` must be removed. It is synthetic and protects nothing in itself, but while it is in a public repository anyone can sign artefacts the test Consent Manager accepts, which makes the signature-verification tests worthless as evidence: a reviewer can object that the tests only show the code verifies signatures made with a key everyone has.

Required:

1. `make keys` generates both Consent Manager key pairs into `seed/keys/` at setup time, **randomly, not derived from the recorded seed**. Deriving key material from a documented seed would let anyone holding the seed regenerate the private key, which is the same exposure as committing it and would defeat the whole point of this section.

   Reproducibility then has two sources rather than one, and the method section must say so: the recorded seed determines the fixture **data**; keys are per-deployment; and the committed signed test vectors in section 6 are what pin signature **behaviour** across machines. A clean clone can verify signatures without being able to produce them, which is the correct asymmetry.
2. `seed/keys/` added to `.gitignore`.
3. `git rm --cached seed/keys/test_cm_private.pem`, then rotate: the old key is in the git history forever, so generate new ones rather than re-committing the same material as "now ignored".
4. `make seed` fails with a clear message if the keys are absent, pointing at `make keys`.

## 6. Test vectors to generate

Commit these as fixtures, with the private keys absent and the public keys present, so signature verification is testable from a clean clone without the signing capability.

| # | Vector | Expected |
|---|---|---|
| V1 | Valid artefact, RS256 | Verifies |
| V2 | Valid artefact, ES256, second CM | Verifies |
| V3 | V1 with one byte of the signature flipped | `SIGNATURE_INVALID` |
| V4 | V1 with `purposes` extended after signing | `SIGNATURE_INVALID` |
| V5 | V1 with members reordered, nothing else changed | Verifies. This is the test that proves JCS is actually being used |
| V6 | V1 with `consentStart` rewritten as `...T00:00:00.000Z` | `SIGNATURE_INVALID`. Shows the timestamp rule is enforced by the bytes, not by a check |
| V7 | V1 with `"supersedes": null` | `SCHEMA_INVALID` |
| V8 | V1 with `signature.alg` present | `SCHEMA_INVALID` |
| V9 | V1 with an unknown member added | `SCHEMA_INVALID` |
| V10 | V1's signature value placed on a withdrawal document with the same `cmId` | `SIGNATURE_INVALID`. The domain-separation test |
| V11 | Withdrawal signed by CM B targeting CM A's artefact | `WITHDRAWAL_ISSUER_MISMATCH` |
| V12 | Artefact from CM B with `supersedes` naming CM A's artefact | `CROSS_ISSUER_SUPERSESSION` |
| V13 | Valid artefact signed with a key outside its validity window | `SIGNATURE_INVALID` |
| V14 | Byte-identical replay of V1 | 200, `duplicate: true`, no new rows |
| V15 | Same `artefactId` as V1, different content | 409, `ARTEFACT_CONFLICT` |

V5, V6 and V10 are the three that catch the bugs this specification exists to prevent. If time is short, those three plus V3 and V4 are the minimum.

## 7. New error codes

| Code | HTTP |
|---|---|
| `WITHDRAWAL_ISSUER_MISMATCH` | 422 |
| `CROSS_ISSUER_SUPERSESSION` | 422 |

Added to API.md section 4's table.
