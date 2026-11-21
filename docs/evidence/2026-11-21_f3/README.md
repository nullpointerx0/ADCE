# F3, per-lineage crypto-shredding: evidence, 2026-11-21

Feature F3 (FEATURES_V2.md): a designated column encrypted under a per-lineage key that lives in a key store outside PostgreSQL, the key marked destroyed in the withdrawal's own transaction and then deleted from the store. This is the technique of Scope et al. (DEXA 2021), integrated with consent state and measured; it is not a new one. Branch `v2/f3-crypto-shredding`. The design choice, made at gate G2 (2026-11-21), and the limits: `docs/DECISIONS.md` D12.

## Why the key store is outside PostgreSQL

FEATURES_V2 kept the wrapped data key in a PostgreSQL table. A base backup or WAL segment taken before a withdrawal then contains the ciphertext and the wrapped key, and with the deployment key (KEK) it decrypts after the live key is destroyed: F3.3, the feature's whole claim, would fail honestly. So the wrapped key lives in a key store on the second MongoDB (a keys database, a service user that can find, insert and remove in one collection), and PostgreSQL holds ciphertext and `consent.lineage_key (lineage_id, created_at, destroyed_at)`, which is metadata only.

## What was checked

| Check | Result |
|---|---|
| Attack tests F3.1 to F3.6, the key-store role, wrong and missing KEK, tamper and lineage binding, written first | 13 pass in `tests/adversarial/test_f3_shredding.py`, 2 more in `tests/integration/test_ingestion.py` (the withdrawal deletes the key before responding; no member without a key service); the whole suite 808 pass |
| F3.2: after a withdrawal, before the key is deleted from the store | decrypt returns `None` (the metadata the withdrawal wrote in its own transaction already says destroyed); not an exception, not plaintext |
| F3.3: a copy of everything PostgreSQL holds about the lineage, taken before the withdrawal, then withdrawal and key destruction | the copy holds ciphertext and metadata only (the key table has no key column); with the KEK and the restored ciphertext the key store has no key (`NoKey`); no plaintext appears in the copy |
| The stated limit, tested | a copy of the key store taken before the withdrawal, with the KEK, still decrypts |
| Verifier on all policies | 32 of 32 clauses FAITHFUL: the read predicate is untouched by F3, and the proof does not cover key state |
| `make smoke-http` against the rebuilt container (it now carries the key-service setting) | 11 of 11 |
| Demo panel `#shred` (`?run=shred`) | runs through the page server; the page tests pass |

## Measurements (F3.7)

Harness `python -m bench.f3`, run `20261121T155800Z-f3`: commit `6419d0999f38`, 1,000 customer rows of one lineage read as `adce_app` under a purpose through row-level security, 10 repetitions (100 rows for the uncached arm). Baseline: the plain read of a text column in the same harness (the `v1-baseline` tag cannot run this harness; gate G2, 2026-11-21). Preliminary: one machine, one run of each cell, median with min and max.

| Operation | microseconds per row | over the plain read |
|---|---|---|
| plain read of a text column | 5.5 (5.0, 5.7) | 1.0x |
| encrypted read, key cached | 482.3 (442.5, 559.7) | 88x |
| encrypted read, key fetched for every row | 28696.2 (27268.7, 31513.6) | 5251x |
| encrypt a value (write path, key cached) | 973.4 (932.2, 1117.3) | 178x |

The cost is dominated by round trips, not by AES: every decrypt asks PostgreSQL whether the lineage's key is destroyed (that check is what makes withdrawal take effect at commit), and an uncached key is a key-store round trip on a new client connection for every row. A production reader would batch the destroyed-flag check; this module does not. The designated column cannot be filtered or indexed, so any predicate over it is a scan.

## What F3 does not do (also in README, OVERVIEW and DECISIONS D12)

- A backup of the key store taken before the withdrawal defeats it: the guarantee is about destruction onward.
- The KEK is in the application process. A KMS or HSM is the production answer; it is not built.
- Lose the KEK and every designated column is unreadable: a total loss, not a graceful degradation.
- Decryption is in the application. `app.decrypt_col` as a SQL function, as FEATURES_V2 first designed, does not exist: the database cannot be asked to decrypt, and tests F3.4 and F3.5 are reinterpreted accordingly (no purpose: no rows reach the application's decrypt; no SECURITY DEFINER function reaches a governed table).
- The column `national_id_enc` is added beside the existing ones; converting an existing text column to bytea, the breaking migration FEATURES_V2 mentions, was not done because it would break every writer. The seed does not populate it.
- Only a withdrawal destroys a key. Expiry and the data-life sweep delete rows but not keys.
- A process that held the data key in memory keeps it (the module caches keys and checks the destroyed flag first, but memory is not scrubbed).
- One run of each cell on one machine; no confidence intervals.
