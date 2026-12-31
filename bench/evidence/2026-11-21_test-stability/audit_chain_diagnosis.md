# Audit chain: diagnosis (Part A, step 1), 2026-11-21

Question: the demo page was reported to show a broken audit chain. Is the chain broken, and if the page can show BROKEN on a database nobody
tampered with, why?

## What was checked, and the result

| Check | Result |
|---|---|
| Freshly seeded default database, `python -m adce.audit.chain verify` | VALID, 224 entries |
| Same database, `POST /v1/audit/verify` on the running API | VALID |
| Same, anchored verification (`python -m adce.audit.anchor verify`) | valid, no anchors yet (the seed empties the anchor store) |
| The page's audit panel (`demo/live_audit.py`) | live chain VALID before and after; BROKEN only on the rolled-back copies |
| After the full test suite, and after `live_withdraw`, `live_stale`, `live_asof`, `live_shred` | VALID (235 entries, latest event 416, anchored) |
| After the ingestion test module's teardown, which rewinds the log | chain VALID |
| Large seed (`make seed-large`, 7,881 entries), chain by module, by anchored verifier, by HTTP | VALID three ways |

So the chain itself was never found broken. The hypotheses "the seed truncates the log", "the head is reset", "the verifier has a bug",
"the panel reads another source" and "the large seed breaks it" were each tested and rejected.

## What can make the page say BROKEN on an untouched database

Two things, both reproduced.

1. **The tamper demonstration beside a live VALID badge.** `live_audit.py` edits an entry inside a transaction that always rolls back and
   verifies the copy: BROKEN, at the edited entry, by design. The panel put that next to the live VALID badge with no label saying which was
   which. Fixed: each result is now tagged `LIVE chain` or `TAMPERED COPY, rolled back`, and the closing line says the database was not changed.
2. **A log rewound while signed anchors survive.** The ingestion and erasure tests add log entries and, at module teardown, delete them and put
   the chain head back. If a signed anchor is written while those entries exist, in the real anchor store, the anchor outlives the rewind. The
   chain is still VALID (it is internally consistent); the anchored verifier says `CHAIN_SHORTER_THAN_ANCHOR`, which is correct: an anchor says
   the log once had more entries than it has now.

   Reproduced on 2026-11-21 by a test written for this step: `test_the_audit_panel_script...` ran `live_audit.main()`, which anchors the head
   in the store the environment names; the default is the real store. The anchor landed at position 227 while the module's three test entries
   existed; the teardown rewound the chain to 224; the page's state strip then showed chain VALID, anchors FAILED
   (`CHAIN_SHORTER_THAN_ANCHOR`). The same mechanism would follow from anything that anchors the real store (the API's withdrawal anchoring, a
   running `make anchor-watch`, the page's own audit panel) while a rewinding test module is mid-run, or from restoring an older dump while
   newer anchors remain.

   This cannot be shown to be what was seen on the earlier occasion; it is the one way found to make a clean-looking database fail
   verification, and it is the one that fits "BROKEN after a test or demo session".

## Fixes

- `tests/conftest.py`: a session fixture points `ANCHOR_DATABASE` at the test anchor database for the whole run, so no test can write an anchor to
  the real store. Checked: after the new tests, the real store still holds 0 anchors and the state strip shows chain VALID, anchors ok.
- The live state strip reports the chain's verdict and the anchors' verdict as two separate badges, with the reason for either failing.
- The audit panel labels live results and tampered copies.
- Repair of a real store that holds anchors ahead of the log: `make seed` (it empties the anchor store with the rest) or
  `python -m adce.audit.anchor reset`. Both discard anchors; use them on demonstration data only.

## Tests added

`tests/integration/test_audit_demo_paths.py`: a clean database verifies VALID by the module, the HTTP route, the command line and the state
strip; the head the trigger keeps equals the head the walk finds; ingest and withdraw grow the chain by exactly their events and it stays VALID,
with the strip's principal, artefact, audit and row counts moving as expected and the rows falling after erasure; tampering breaks the rolled-back
copy at the right entry (the edited entry, and the entry after it when the hash is recomputed) and leaves the live chain untouched; with anchors
(a test store) a rewrite and a cut tail are VALID to the chain and BROKEN to the anchors; a rewound log with surviving anchors is reported
by the anchors and not by the chain.
