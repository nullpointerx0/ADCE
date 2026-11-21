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
| `supersedes` is either omitted or a UUID string. Never `null` | Same reason. *(Corrected 2026-11-21: the section 1 example still showed `"supersedes": null`; it now omits the member, as a root artefact must.)* |
| No members outside the schema. An unknown member is rejected, not ignored | An ignored member is a channel; a rejected one is not. This makes the format strict, which is correct for a signed document and means every extension needs a version bump |
| `version` is the artefact's own version counter, not the format version. Format version lives in the `adce-v1` prefix | They were conflated before |
| No string member contains U+0000 to U+001F, U+007F, or U+0080 to U+009F (section 6a item 10) | PostgreSQL text cannot hold U+0000, and the rest are invisible in output, useful only for confusing a log reader or a diff |
| Every string and array is bounded: handles 256 characters, purpose text 1024, codes 64, `signature.value` 683; at most 32 purposes and 16 categories (section 6a item 10) | Unbounded input reaches canonicalisation and projection. Bounding it is free now and a format version later |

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

   8b. For an artefact, check every purpose code against `consent.purpose` and every category code against `consent.data_category`. Unregistered purpose: `UNKNOWN_PURPOSE`, 422. Unregistered category: `UNKNOWN_CATEGORY`, 422. After the signature check, so that only an authenticated Consent Manager learns which codes this fiduciary registers (section 6a item 11). *(Added 2026-11-01, before the freeze took effect.)*
9. Only now may anything be written. Store the raw bytes in MongoDB, then project in one PostgreSQL transaction.

Steps 1 to 8b write nothing to PostgreSQL. A rejected document is recorded only in the MongoDB collection `cm_messages` (DATA_MODEL section 5), with the rejection code, because the rejections are themselves evidence and because group F attacks assert on them. *(Amended 2026-11-01: this said `consent.cm_messages`, a PostgreSQL table that does not exist.)*

The no-PostgreSQL-write rule is a security property, not a convenience: a document no one has authenticated must not be able to cause a write to the enforcement database. Three requirements on ingestion (M2) follow from it:

1. **Recording a rejection never changes the response.** A bad signature is 422 whether or not the rejection reached MongoDB. Every rejection is written to the application log; the MongoDB write is best effort.
2. **What is stored of a rejected document is bounded.** Its bytes are attacker-controlled and unbounded, so `cm_messages` keeps the first N kilobytes, the length, and the sha256 of the whole, and rejections are rate limited per source. Otherwise the evidence store is a disk-exhaustion target. N and the rate are set in M2, each with its reason.
3. **Rejection counters are process metrics,** never a PostgreSQL table, for the same reason as the rule itself.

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

**Implemented 2026-11-01 (FIXES.md item 13).** `make keys` (`adce.seed.keys`) writes an RS256 and an ES256 pair, from operating-system randomness, and refuses to overwrite existing keys. `seed/keys/` is ignored and nothing under it is tracked; its README moved to `seed/README.md`. The old pair was rotated, not just unstaged: the seeded RS256 Consent Manager is registered with the public half of a newly generated pair, and an artefact signed with the private key from commit `2bfded2` is `SIGNATURE_INVALID` at step 6 against the seeded registry. The seed's fingerprint leaves the public keys out, so it stays a function of the seed alone. `.dockerignore` keeps `seed/keys/` out of the image's build context.

## 6. Test vectors to generate

Commit these as fixtures, with the private keys absent and the public keys present, so signature verification is testable from a clean clone without the signing capability.

| # | Vector | Expected |
|---|---|---|
| V1 | Valid artefact, RS256 | Verifies |
| V2 | Valid artefact, ES256, second CM | Verifies |
| V3 | V1 with one byte of the signature flipped | `SIGNATURE_INVALID` |
| V4 | V1 with `purposes` extended after signing | `SIGNATURE_INVALID` |
| V5 | V1 with members reordered, nothing else changed | Verifies. This is the test that proves JCS is actually being used |
| V6 | V1 with `consentStart` rewritten as `...T00:00:00.000Z` | `SCHEMA_INVALID`, step 3 *(amended 2026-11-01, section 6a item 6; was `SIGNATURE_INVALID`)* |
| V6b | V1 with `consentExpiry` changed from `...T00:00:00Z` to `...T00:00:01Z` | `SIGNATURE_INVALID`, step 6. What V6 used to show: the signature covers the timestamp's bytes |
| V7 | V1 with `"supersedes": null` | `SCHEMA_INVALID` |
| V8 | V1 with `signature.alg` present | `SCHEMA_INVALID` |
| V9 | V1 with an unknown member added | `SCHEMA_INVALID` |
| V10 | V1's signature value placed on a withdrawal document with the same `cmId` | `SIGNATURE_INVALID`. The domain-separation test |
| V11 | Withdrawal signed by CM B targeting CM A's artefact | `WITHDRAWAL_ISSUER_MISMATCH` |
| V12 | Artefact from CM B with `supersedes` naming CM A's artefact | `CROSS_ISSUER_SUPERSESSION` |
| V13 | Valid artefact signed with a key outside its validity window | `SIGNATURE_INVALID` |
| V14 | Byte-identical replay of V1 | 200, `duplicate: true`, no new rows |
| V15 | Same `artefactId` as V1, different content | 409, `ARTEFACT_CONFLICT` |

V5, V6 (with V6b) and V10 are the three that catch the bugs this specification exists to prevent. If time is short, those three plus V3 and V4 are the minimum.

**As implemented (FIXES.md item 4, 2026-11-01).** The vectors are in `tests/vectors/signing/vectors.json`, written by `tests/vectors/signing/generate.py` with fresh random keys whose private halves are never written down. Each vector records its expected code and the verification step (section 3) that must produce it, and each negative vector names a base vector that verifies and differs from it in the one respect under test, so it cannot pass by failing earlier than intended. V14 and V15 are checked at the level the signing layer can reach, the content digest and the duplicate/conflict decision; their HTTP half (200 with no new rows, 409) arrives with ingestion in M2.

V10 alone does not test domain separation: `docType` is inside the signed body, so a verifier without the `adce-v1:<docType>:` prefix still rejects it. V17 and V18 do. Additional vectors:

| # | Vector | Expected |
|---|---|---|
| V16 | V1 with a duplicated member name | `SCHEMA_INVALID`, step 1 |
| V17 | V1 signed over JCS without the `adce-v1:<docType>:` prefix | `SIGNATURE_INVALID`. Verifies under a verifier that drops the prefix, so it catches one |
| V18 | V1 signed with an `adce-v2:` prefix | `SIGNATURE_INVALID` |
| V19 | V1 with the signature base64url padded | `SCHEMA_INVALID` |
| V20 | Valid withdrawal by CM A of its own artefact (base for V10) | Verifies |
| V21 | Valid withdrawal by CM B of its own artefact (base for V11) | Verifies |
| V22 | Valid artefact by CM A superseding its own artefact | Verifies |
| V23 | Valid artefact by CM C inside its key's validity window (base for V13) | Verifies |
| V24 | V2 with a DER-encoded ES256 signature instead of R‖S | `SIGNATURE_INVALID` |
| V25 | Artefact naming an unregistered Consent Manager | `UNKNOWN_CM` |
| V26 | Artefact with `consentExpiry` before `consentStart` | `SCHEMA_INVALID` |
| V27 | Withdrawal of an unknown artefact | `ARTEFACT_NOT_FOUND` |
| V28 | Artefact superseding an unknown artefact | `ARTEFACT_NOT_FOUND` |
| V29 | V1 with no `signature` member | `SCHEMA_INVALID` |
| V30 | Valid artefact with Devanagari purpose text and a quote | Verifies. *(Amended 2026-11-01: it also carried U+0001, now refused by section 6a item 10. Both serialisers escape a control character identically, so the raw non-ASCII UTF-8 was always what told them apart; with JCS replaced by sorted compact `json.dumps`, V30 still fails and V1 still passes.)* **This, not V5, is the vector that proves JCS is used:** for ASCII documents with integers, sorted compact `json.dumps` produces the same bytes as JCS, so a verifier using it passes V1 to V29; it fails V30, because JCS emits raw UTF-8 where `json.dumps` escapes |
| V31 | V1 with a non-canonical base64url signature (non-zero trailing bits) | `SCHEMA_INVALID`, step 3 |
| V32 | V1 with a lone surrogate in the principal handle | `SCHEMA_INVALID`, step 3 |
| V33 | Artefact with `dataLifeDays` above 36500 | `SCHEMA_INVALID`, step 3 |
| V34 | V1 with `version` 2**60 | `SCHEMA_INVALID`, step 3, by the schema's maximum. JCS's own integer refusal is unreachable, since every integer member has a maximum inside JCS's range |
| V35 | Artefact with `consentExpiry` `"infinity"`, signed | `SCHEMA_INVALID`, step 3 (the pattern; the database refuses it too, migration 015) |
| V36 | Artefact with `consentExpiry` `...T24:00:00Z`, signed | `SCHEMA_INVALID`, step 3. The same instant as the next day's `T00:00:00Z`, so a second encoding |
| V37 | Artefact whose Consent Manager signed `consentStart` as `...T00:00:00.000Z` | `SCHEMA_INVALID`, step 3. With V6, what pins section 6a item 6 |
| V38 | Artefact with a NUL in the principal handle, signed | `SCHEMA_INVALID`, step 3 (section 6a item 10) |
| V39 | Artefact with U+009B (a C1 control) in purpose text, signed | `SCHEMA_INVALID`, step 3 |
| V40 | Artefact with a 257-character principal handle, signed | `SCHEMA_INVALID`, step 3 |
| V41 | Artefact with 33 purposes, signed | `SCHEMA_INVALID`, step 3 |
| V42 | Artefact with 17 categories, signed | `SCHEMA_INVALID`, step 3 |
| V43 | V1 with a 684-character `signature.value` | `SCHEMA_INVALID`, step 3 |
| V44 | Artefact whose `artefactId` ends in a newline, signed | `SCHEMA_INVALID`, step 3. The uuid pattern admits it under Python's `$`; the control-character rule refuses it |
| V45 | Artefact naming a purpose the fiduciary has not registered, signed | `UNKNOWN_PURPOSE`, step 8b |
| V46 | Artefact naming a category the fiduciary has not registered, signed | `UNKNOWN_CATEGORY`, step 8b |

## 6a. Gaps resolved while implementing (2026-11-01)

These were not stated above. Each is now normative. Items 1 to 9 were reviewed and settled on 2026-11-01, and items 10 and 11 were added the same day, after that review: **the format as amended on 2026-11-01 is the one that freezes.**

**Frozen on 2026-11-21.** The seed now signs every fixture and posts it through ingestion (FIXES.md item 12, gate decision G2-14), so stored signatures depend on these bytes; the commit is recorded in section 6b. From here on a change to the signed format is `adce-v2`, with new vectors.

**The freeze takes effect with FIXES.md item 12, when the first fixture is signed.** Until then no stored signature depends on these bytes and an amendment costs nothing; from then on a change is a new format version (`adce-v2`), not an edit. The vectors can still be regenerated with fresh keys; their expected outcomes cannot change. *(Amended 2026-11-01: this said the format was frozen as of that date, which was true on paper only, since nothing had been signed.)*

1. **Algorithms are the JOSE ones their names denote** (RFC 7518). RS256 is RSASSA-PKCS1-v1_5 with SHA-256. ES256 is ECDSA on P-256 with SHA-256, and the signature is the 64-byte `R‖S` form, not DER (V24).
2. **`signature.value` is base64url without padding,** canonical only: padding (V19) or non-zero trailing bits (V31) are `SCHEMA_INVALID` at step 3, before any signature check. The `signature` object holds `value` and nothing else; any other member is `SCHEMA_INVALID`, with `alg` refused already at step 2 (V8).
3. **Duplicate member names are refused at step 1,** `SCHEMA_INVALID` (V16). JCS assumes I-JSON, which forbids them, and Python's parser would silently keep the last value, so a different parser reading the stored evidence could see a different purpose set from the one verified. Non-JSON constants (`NaN`, `Infinity`) are refused at step 1 as well. Numbers must be integers.
4. **An unknown target at step 7, or an unknown superseded artefact at step 8,** is `ARTEFACT_NOT_FOUND` (404), the code API.md already defines (V27, V28).
5. **`content_digest` is the sha256 of the signing input:** the canonical document without its signature, prefix included. Not the raw bytes, which differ for the same document (V5), and not including the signature, because ES256 signatures are randomised and an identical artefact re-signed would otherwise be a conflict rather than a duplicate.
6. **Timestamps are `YYYY-MM-DDTHH:MM:SSZ`, second precision, no fraction, no offset,** enforced by the schema at step 3 whoever added the fraction: V6 (rewritten after signing) and V37 (signed that way) are both `SCHEMA_INVALID`. Accepting a signed `.000Z` would make two encodings of one instant valid, which is what section 2 forbids. Values the pattern admits but that are not instants (`T24:00:00Z`, a 30 February) are refused at step 3 as well (V36). That the signature covers the timestamp's bytes is tested by V6b.

   **Consequence for the official format.** Real Consent Managers commonly emit milliseconds, and no adapter can normalise a timestamp after signing, because normalising changes the signed bytes and the signature then fails. So the reference format requires second precision, and the official format, when it arrives, needs an adapter carrying that format's own canonicalisation rule, verified over that format's bytes, rather than a translation layer that rewrites documents into this one. Signing over canonical bytes moves canonicalisation inside the trust boundary: no one but the signer can do it.
7. **Anything JCS refuses is `SCHEMA_INVALID` at step 3.** Of what JCS refuses, only a lone surrogate (V32) reaches it; an integer beyond 2**53 is refused first by the schema's maximum (V34). Without this the canonicaliser's own error escaped verification, which ingestion would have returned as a 500.
8. **Every value the predicate computes with is finite and bounded.** The finding is a class, not an instance. The predicate runs per row, so an arithmetic error in it does not reject one document: it takes out the read path for every query that reaches the row, a denial of service reachable through a document that passes signature verification. And a non-finite time fails open rather than closed: `'infinity'` plus any data life is later than every `t`. The members of the class, swept 2026-11-01:

   | Input | Hazard | Bound | Where |
   |---|---|---|---|
   | `dataLifeDays` | the data-life sum leaves the `timestamptz` range and raises | 1 to 36500 | schema (V33), migration 014 |
   | `consentStart`, `consentExpiry` | `'infinity'` passes `expiry > start` and means consent that never expires; psycopg cannot load it | finite; the schema's four-digit year | schema pattern (V35), migration 015 |
   | `collected_at` on governed rows | `'infinity'` passes the INSERT WITH CHECK and never leaves its data life; a value near the `timestamptz` maximum, inserted under a short data life, makes every read of the table raise once a valid supersession lengthens it; a future value inside the range extends retention at will | finite, before 10000-01-01 (migration 015); and `adce_app` cannot supply it at all, so the default applies (migration 018, DECISIONS.md D1) |
   | `key_valid_from`, `key_valid_to` | psycopg cannot load an infinite time, so verification raises for every document from that Consent Manager | finite | migration 015 |

   **36500 days is arbitrary,** and is stated as such: it is longer than any plausible retention period and well inside the timestamp range, and nothing else selects it. An over-long value is rejected, never clamped, because clamping would change the meaning of signed content. **10000-01-01** is the first instant the schema's four-digit year cannot express; with 36500 days added it stays in range, and psycopg can load every value below it.

   Each bound is a proof assumption in `semantics.ASSUMPTIONS`, so each needs an SMT encoder at M6 under POLICY_COMPILER section 5's rule. Tested by tests/adversarial/test_predicate_ranges.py, which also reproduces both attacks on `collected_at` with the bound dropped.
9. **Rejections are recorded in MongoDB `cm_messages`,** never PostgreSQL. Section 3 said `consent.cm_messages`; DATA_MODEL was right and section 3 is amended, with the three requirements that follow for M2.
10. **Strings carry no control characters, and every string and array is bounded.** No string member may contain U+0000 to U+001F, U+007F, or U+0080 to U+009F: `SCHEMA_INVALID` at step 3 (V38, V39). The rule is searched over every string, not written into each anchored pattern, because a pattern cannot carry it portably: Python's `$` matches before a trailing newline and JSON Schema validators search patterns, so every anchored pattern in the schemas admits a value ending in a newline (V44). *(Amended 2026-11-20: every pattern in the schemas now ends `$(?!
)`, which means the same under ECMA-262 and Python, so the schema refuses a trailing newline by itself as well; the control-character rule still refuses it independently, and V44's expected outcome, `SCHEMA_INVALID` at step 3, is unchanged. Gate decision G2, 2026-11-20.)* C1 goes one range beyond the original request: a C1 character is as invisible as a C0 one, and the C1 vector asked for (V39) would otherwise verify. Format characters such as U+200B are not refused.

    Lengths: handles 256 characters (V40), purpose text 1024, codes 64, `signature.value` 683 (V43). Arrays: at most 32 purposes (V41) and 16 categories (V42). **683 is arbitrary,** in the same way as 36500: it is the length of an RS256 signature under a 4096-bit key, so it admits every key size up to that and nothing larger, and nothing else selects it. A Consent Manager with a larger RSA key cannot be served under `adce-v1`. **32 and 16 are arbitrary** as well: well above any artefact in the seed, and nothing else selects them.

    The two set caps and the code pattern are enforced by the database too (migration 017) and are proof assumptions in `semantics.ASSUMPTIONS`. The string lengths are not: purpose text is not stored in PostgreSQL and the predicate never reads a handle, so no constraint could back such an assumption.
11. **Unregistered codes are refused at step 8b** (V45, V46), never accepted and ignored. Dropping an unknown purpose at projection would make the projected state differ from the signed document, and the equivalence between evidence and projection is what the design rests on. A fiduciary cannot honour an artefact it does not understand, so refusing it is the correct behaviour rather than the convenient one. Checked before anything is stored, because a document stored in MongoDB that can never project would be retried by reconciliation forever. The operational consequence is in POLICY_COMPILER section 9.

## 6b. Ingestion as built (M2, 2026-11-21)

`src/adce/ingest/service.py` behind `POST /v1/artefacts` and `POST /v1/artefacts/{artefactId}/withdraw`, connecting as `adce_ingest` (gate decision G2-12). Rules beyond section 3 that the server applies, each tested in `tests/integration/test_ingestion.py`:

- **Rejection records** (section 3 requirement 2): `cm_messages` keeps the first 16 KiB of a rejected document, its full length and the sha256 of the whole; at most 60 rejections a minute are recorded per source, counted in the process. Both limits are arbitrary, chosen to keep one bad sender to a few hundred kilobytes a minute; a rejection over the limit is still logged and still refused. Bodies over 256 KiB are refused with 413 before parsing; no document the schemas admit comes near that size.
- **The fiduciary** named by an artefact must be one this deployment serves; otherwise `SCHEMA_INVALID` at step 8b, before anything is stored, so the evidence store never holds a document that can never project.
- **Replays**: an artefact id already projected with the same content digest is 200 with `duplicate: true` and writes nothing; with a different digest it is 409 `ARTEFACT_CONFLICT` (V14 and V15 over HTTP).
- **State**: superseding or withdrawing an artefact that is not the ACTIVE one of its lineage is 409 `INVALID_STATE_TRANSITION`, so a lineage never forks and a second withdrawal queues no second erasure task (attack D6).
- **Withdrawal path**: the signed `targetArtefactId` must equal the path's `artefactId`, else `SCHEMA_INVALID` (gate decision G2-1).
- **Evidence first**: if MongoDB cannot be reached the answer is 503 `EVIDENCE_STORE_UNAVAILABLE` and nothing is projected.

The signed format froze with the commit that made the seed go through ingestion on branch `tier1/phase3-ingest`; its hash is given in DECISIONS.md, gate decision G2-14.

## 7. New error codes

| Code | HTTP |
|---|---|
| `WITHDRAWAL_ISSUER_MISMATCH` | 422 |
| `CROSS_ISSUER_SUPERSESSION` | 422 |
| `UNKNOWN_PURPOSE` | 422 |
| `UNKNOWN_CATEGORY` | 422 |

Added to API.md section 4's table.
