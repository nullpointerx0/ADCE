# What every element of the demo page reads, and what refreshes it (Part A, step 2), 2026-11-21

Three kinds of source, each shown on the page as one small line of text after a result exists (not a badge): **Live, read hh:mm:ss UTC** (a query or script run
against the running database or API), **Recorded date, commit hash** (a file under `docs/evidence/`), **FILE** (the README). Updated after the Part C rollout
(2026-11-21): the demos now sit in four stories plus Evidence and Reference; the rows below say which. Nothing on the page is
hard-coded data; the few numbers written into prose are listed at the end and each is checked by a test against the code that defines it.

| Element | Source | Refreshed by |
|---|---|---|
| Live database state strip: rows per governed table, people by consent state, audit entries | LIVE: fixed queries as the superuser, read only (`demo/ui/dbtools.py` `live_state`) | page load, the Refresh button, and after every action that can change data (withdraw, stale, shred, as-of, seal, audit, ingest, attacks, scripted steps by the page's own request filter; SQL applied for real; reset) |
| Strip: chain head and VALID or BROKEN | LIVE: `adce.audit.chain.verify` as `adce_app` over the whole log | same |
| Strip: anchors status (separate badge) | LIVE: `adce.audit.anchor.verify_configured` reading the anchor store | same |
| Two applications | LIVE: the same SQL as `adce_app` under two purposes (`/api/panels`) | page load, Run both again |
| Withdraw, live: lanes, summary, timings | LIVE: `demo/live_withdraw.py` through the running API, one run (N = 1) | the button |
| Withdraw: benchmark lines under the timings | RECORDED: `docs/evidence/*_s4/*/summary.json` | page load |
| Stale readers, Shredding a key, The past judged, Constraint probes | LIVE: `demo/live_stale.py`, `live_shred.py`, `live_asof.py` (and `live_replay.py`), `live_seal.py`, each one run | their buttons |
| Signed ingestion | LIVE: `demo/live_ingest.py` through the running API | the buttons |
| The verifier | LIVE: `demo/live_verifier.py`, Z3 over the installed policies; a mutation inside a transaction that rolls back | the button |
| Ask it yourself, query bar | LIVE: `adce_app`, chosen purpose, chosen query (`/api/query`), writes rolled back | the button |
| Ask it yourself, SQL box | LIVE: `adce_demo`, one statement, preview rolled back or applied (`/api/sql`) | the button; Reset demo data runs `make seed`'s command |
| Data browser | LIVE: fixed parameterised queries over an allowlist of tables and columns, as the superuser and as `adce_app` (`/api/browse`) | the button, previous and next page |
| Attacks | LIVE: five fixed statements (`/api/attack/*`) | their buttons |
| Scale: people by state, rows visible per purpose | LIVE: `demo/live_scale.py` | page load, the button |
| The audit chain | LIVE chain verification; TAMPERED COPY results from transactions that roll back (`demo/live_audit.py`) | the button |
| Measured results: E2, E3, large seed, load, arm 3, limitations | RECORDED: `docs/evidence/*_s4`, `*_e3_large`, `*_e2_load`, `*-e3arm3` files, tagged with date and commit | page load |
| E1 attack matrix | RECORDED: `docs/evidence/*_e1/matrix.json` | page load |
| Scripted steps | LIVE: the command-line scripts, output shown verbatim | their buttons |
| Status page | FILE: `README.md`, served at `/status` | when opened |

## Numbers written into the page's prose

Each is asserted equal to its source by `tests/unit/test_demo_page.py`:

| Text | Source |
|---|---|
| "gives it 20 transactions" | `TXNS` in `demo/live_withdraw.py` |
| "declares a 2 second bound", "3600 seconds" | `BOUND` and `_begin(3600)` in `demo/live_stale.py` |
| "stops after 10 seconds", "at most 50 rows" | `TIMEOUT_MS`, `ROW_CAP` in `demo/ui/dbtools.py` |
| "declared bound (5 s unless the session says otherwise)" | `STALE_DEFAULT_SECONDS` in `adce/compiler/semantics.py` |

Prose claims without numbers (the status paragraph, the lead paragraph) are statements about what is built; they were checked against
`README.md` in the claim audit of 2026-11-21 and are revisited in Part C.

## Controls that change shared data

Marked with the `mutates` class and the `data-mutates` attribute, shown with the same label (`changes data`): the withdrawal buttons, stale
readers, shredding, as-of, the audit panel (it writes an anchor), every ingestion button, every scripted step, Apply for real and Reset demo
data. The one attribute is what Part B hides in public mode.


## After the Part C rollout (2026-11-21)

| Element | Source | Refreshed by |
|---|---|---|
| Audit chain, live blocks (the latest five entries, VALID or BROKEN) | LIVE: `GET /api/chain`, `adce.audit.chain` rows read as `adce_app` | page load, and after every action that refreshes the strip |
| Audit chain, tampered blocks | LIVE: `demo/live_audit.py`, edits inside transactions that roll back; the block data comes from `_blocks` | the Tamper with a copy button |
| Scale chart, overhead against rows read | RECORDED: `docs/evidence/*_s4/*/summary.json` (default seed) and `*_e3_large/*/summary.json`, each with its date and commit in the stamp | page load |
| People and purposes | LIVE: `demo/live_scale.py` | the Count again button |
| Status (Built, Measured, Cut) | Written in the page from the README's status table; `tests/unit/test_demo_page.py` checks that the README holds each claim it makes | edited with the README |
| Measured results (one key sentence, tables, methodology) | RECORDED: the same summary files, and `*_e2_load`, `*-e3arm3` | page load |
| Attack matrix (E1 grid and full table) | RECORDED: `docs/evidence/*_e1/matrix.json`, with date and commit in the stamp | page load |
| Page fonts | `demo/ui/fonts/` (Atkinson Hyperlegible 400 and 700, OFL; source in `NOTICE.md`) | never |
