# ADCE demonstration: guide

**This file is the guide**, for anyone who wants to run the demonstration without asking. The presenter's script, with timings and what to do when a step fails, is [RUNSHEET.md](RUNSHEET.md).

All data in this demonstration is synthetic: generated people, accounts and transactions, no real ones.

## 1. What this is, and what it is not

ADCE (Artefact-Driven Consent Enforcement) makes PostgreSQL enforce consent. Each row of personal data is tagged with the consent artefact it was collected under: a signed record of what a person agreed to. Every query declares a purpose: the reason it wants the data. Row-level security policies, rules PostgreSQL applies to every row a query touches, then decide row by row whether that purpose may see that row. The application never checks consent itself.

The branch `demo/presentation` is a presentation layer over one commit of `main`, tagged `demo-2026-11-02`. It never merges into `main`. It adds the `demo/` directory and some Makefile targets, and nothing else:

```
git diff --stat main -- src migrations tests      # prints nothing
```

So the system you are looking at is `main`, the code its test suite covers. `make demo-catalog` runs that diff live, so anyone can check it during a presentation.

### Words used in this guide

| Term | Meaning |
|---|---|
| **Principal** | The person the data is about. Each has a handle such as `fixture-active@testcm` |
| **Consent artefact** (artefact) | One signed consent record: which purposes, which categories of data, from when until when, and how long data may be kept |
| **Consent Manager** | The outside service that holds a person's consents and sends signed artefacts and withdrawals. Here it is simulated |
| **Purpose** | A registered reason for using data, such as `LOAN_ASSESSMENT` or `CROSS_SELL`. A query declares one; rows are visible only if the artefact covers it |
| **Data category** | The kind of data a table holds, for example `LOAN_DETAILS` for loan applications. An artefact lists the categories it covers |
| **Data life** | How many days after collection a row may still be used, set by the artefact. Older rows are hidden even while consent is in force |
| **Lineage** | A chain of artefacts for one principal, where each new artefact replaces (supersedes) the previous one. Rows are tagged with their lineage, so a replacement takes effect without rewriting them |
| **Governed table** | A table of personal data whose rows are filtered by consent: `app.customer`, `app.account`, `app.txn` (transactions) and `app.loan_application` |
| **`adce_app`** | The database role the application connects as. Not the tables' owner and not a superuser |
| **Lifecycle role** (`adce_lifecycle`) | The role that erases data no purpose may see any longer, such as after a withdrawal |
| **Table owner, superuser** | The role that owns the tables (`adce_owner`, filtered like everyone else) and PostgreSQL's administrator role (not filtered; a stated limitation) |
| **Seed, fixture principals** | The seed is the synthetic data, generated the same way every time. Fixture principals are a few at fixed handles, each in one interesting state |
| **F6** | The fixture principal `fixture-no-loan-details@testcm`, named after its row in the project's test plan |
| **M2 to M7** | Milestones in the project roadmap; section 7 says which ones this demonstration stops short of |
| **References on screen** | The scripts and the page cite the design documents on `main` (section 8): `D2`, `D7` are entries in DECISIONS.md; `FR3.4`, `FR3.5` are numbered requirements in the PRD; `A5b`, `D3`, `D7`, `F6` in test names are attacks and fixtures in the test plan, TESTING.md and TESTING_V2.md |

## 2. Prerequisites

- **Docker** with Docker Compose.
- **Python 3.11 or later.** CI and the API image use 3.12.
- **GNU make**, and on Windows a bash shell (Git Bash works).
- **Network access once**, to build the images. After that, the demonstration runs without network.

**`make keys` must run before `make seed`.** No private key is committed to the repository. `make keys` generates a fresh key pair for each simulated Consent Manager into `seed/keys/`, which git ignores. Without them, `make seed` stops and tells you to run `make keys`.

## 3. First run

From a fresh clone:

```
git checkout demo/presentation
cp .env.example .env
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
make install
make keys
docker compose build        # needs network, once
make demo                   # 30 s
```

Times measured on the development machine, with the images already built. With images built, starting the services takes about 7 s, migrating about 2 s, seeding about 13 s, and the full test suite about 43 s (clean-clone run, `docs/evidence/2026-11-21_cleanclone/`). Building the API image for the first time depends on the network.

`make demo` leaves the database migrated and seeded, which is what every other command below expects.

## 4. The commands

| Command | Changes the database? | Time |
|---|---|---|
| `make demo` | Rebuilds it from empty | 30 s |
| `make demo-scenarios` | No; temporary rows are removed | under 1 s |
| `make demo-controls` | Temporarily; restored before it ends | 28 s |
| `make demo-catalog` | No | under 1 s |
| `make demo-psql` | Only what you type | interactive |
| `make demo-ui` | No | starts in about 1 s |
| `make demo-withdraw` | Yes: withdraws one principal | under 1 s |
| `make seed` | Yes: reloads the seed | under 1 s |

### `make demo`

Nine steps, run without pausing:

1. Drop the database, start the services, migrate, seed, and run the whole test suite.
2. Run the same SQL under two purposes.
3. Read with no purpose declared.
4. Read as the table owner, then as the superuser.
5. Supersede an artefact with a narrower one: the new artefact drops a purpose, and the rows tagged under the old one follow it without being rewritten.
6. Insert into a lineage whose current artefact does not cover the declared purpose.
7. Erase data as the lifecycle role.
8. Try to switch purpose inside one statement, row by row, to read rows under two purposes at once (the project's test plan calls this attack A5b).
9. Show the query plan.

Each step prints the role it connected as, the purpose it declared, the exact SQL and the result.

What correct output looks like:
- step 1 ends with `414 passed`;
- step 2 returns 57 rows under LOAN_ASSESSMENT and 0 under CROSS_SELL;
- steps 3 and 4 return 0 rows for no purpose and for the table owner, and every row for the superuser, which is stated on screen as a known limitation;
- step 5 shows `unchanged: True` for every row;
- steps 6 and 8 show a refusal with `SQLSTATE 42501`, PostgreSQL's code for "insufficient privilege", each next to a case that succeeds;
- step 9 marks three index-only scans with `Heap Fetches: 0`: the consent checks are answered from indexes alone, without reading table rows.

`python -u demo/demo.py --only N` runs one step, and `--from N` resumes from step N. A recorded run is in `recordings/run.txt`.

### `make demo-scenarios`

Six scenarios, each denial shown next to a case that succeeds:

- **a.** A three-table join (customer, account, txn) under two purposes.
- **b.** Insert, update and delete succeeding under a covering purpose, and the same update affecting nothing under another.
- **c.** A principal whose consent covers every data category except loans: three tables visible, loan applications hidden.
- **d.** Rows older than their data life hidden, beside a fresh row under the same consent, visible.
- **e.** One principal withdraws, and another principal's rows are unaffected.
- **f.** Signature verification on two tampered documents.

It needs the database `make demo` leaves. Rows that the seed does not contain are created as it runs and deleted before it ends. Recorded in `recordings/scenarios.txt`.

### `make demo-controls`

The negative controls: evidence that the tests really test something. A test that passes proves little on its own; a test that fails when the protection it covers is removed proves it is checking that protection. For each of seven protections, it:
1. runs the protection's tests (they pass);
2. removes the protection (they fail, and the failing test names print);
3. restores it (they pass again).

Code changes exist only inside the test process. Policy changes are reinstall attempts: since the verifier landed (M6), the installer proves every policy first, so the three broken policies (category, clock, lineage) are refused at install and never reach the tables, and the control prints `REFUSED at install` as its second line. The lifecycle control alters the policies directly, not through the installer, and its tests fail as they must. Everything is restored, and the last line confirms that every installed policy matches the one `main` renders. Correct output: four `FAIL, as it must` lines (three code controls and lifecycle), three `REFUSED at install` lines, seven `PASS` lines after restoring, and `Installed policies equal main's rendering: yes`. If it is interrupted, run `python demo/demo_mutations.py restore`. Recorded in `recordings/controls.txt`.

### `make demo-catalog`

Read-only queries showing the database describing itself:
- every policy, with its text for one table;
- row-level security enabled and forced on all four governed tables;
- the runtime roles, none of them superuser or able to bypass row-level security;
- the column privileges that stop the application role from changing a row's consent tags or its collection time;
- that no runtime role can call `set_config`, the PostgreSQL function that would let a statement change its own declared purpose part-way through;
- the git state, including the empty diff against `main`.

### `make demo-psql`

Opens a psql prompt as the application role, `adce_app`, with LOAN_ASSESSMENT declared, after printing a few queries to try: a withdrawn lineage (0 rows), an active one (rows), and how to switch or clear the purpose. The only bypass is the superuser, and that is listed among the system's limitations.

### `make demo-ui`

Starts the web page on http://127.0.0.1:8765 (section 5). Stop it with Ctrl-C.

### `make demo-withdraw`

Withdraws consent for `fixture-active@testcm` by sending a signed withdrawal to the running API over HTTP, as the Consent Manager would, signed with this clone's test key. The next query sees the change; nothing is restarted or invalidated. Undo it with `make seed`.

### `make seed`

Reloads the default synthetic data through signed ingestion: 13.2 s in the clean-clone run (`docs/evidence/2026-11-21_cleanclone/`). The same seed always produces the same data, and the printed `fingerprint` shows it. It also replaces the large seed.

### `make seed-large`

Loads the large demonstration seed: the default seed exactly as `make seed` builds it (every `fixture-*` person and the 200 `principal*` people keep their ids and rows), plus about 5,000 `pop-*` people with a heavy-tailed number of transactions each (`SCALE=demo`, the default; `SCALE=stress` is about ten times larger and was not run). Artefacts and withdrawals go through signed ingestion, so MongoDB holds the evidence; governed rows are written by the superuser with COPY, as in the default seed. Measured on this machine: 5 min 55 s, 274,017 transactions, a 106 MB database (`docs/evidence/2026-11-21_seed_large/`). Restore the default with `make seed`. `make test-large` checks the loaded large seed; `make test` and CI use only the default seed.

## 5. The UI

Run `make demo-ui` and open **http://127.0.0.1:8765**. It is a separate process from the ADCE API, uses only Python's standard library, and is one HTML file that makes no external requests. Every query runs as `adce_app` through the project's own session helper. The one exception is the "Table owner" button, which connects as the owner, and only to read.

On a 1440x900 screen the two application panels sit below the fold, so scroll down once.

### What is on the page

**The two applications.** The reference scenario from the project's requirements document (the PRD): a loan service declaring LOAN_ASSESSMENT and a marketing dashboard declaring CROSS_SELL, running the same SQL against the same database for the same principal. The loan service sees 57 rows and the marketing dashboard 0. After `make demo-withdraw` in a terminal and a click on **Refresh both**, both show 0.

**Ask it yourself.** Pick a purpose, a principal and a query, then Run. The page shows the role, the declared purpose, the exact SQL, the row count and the first five rows. **Inserts, updates and deletes always roll back**, so nothing you run here changes the data.

**Attack console.** One-click attempts: no purpose, an unknown purpose, the table owner, an insert under the wrong purpose, and switching purpose inside a statement. Each shows 0 rows or the refusal.

**Scripted steps and scenarios.** One button per step 2 to 9 and scenario a to f. Each runs the same script as the command line and shows its output. Step 1 is not a button, because it rebuilds the database under the page.

**Withdraw, live.** Ingests a fresh signed artefact over HTTP, opens a REPEATABLE READ transaction that reads its rows, withdraws it over HTTP, runs the erasure worker for that one task, and shows what the old and a new transaction see after each step. With the large seed loaded, the second button withdraws the existing person with the most transactions instead (thousands of rows). Timings are one run, N = 1.

**Stale readers (F1).** Ingests a fresh artefact and opens two REPEATABLE READ sessions: reader A declares a 2 second bound, reader B raises its own bound to 3600 seconds. A withdrawal over HTTP, both read at once (still served, inside the bound), A reads after its bound (0 rows), B reads again (still served: a session can raise its own bound), then the fence worker runs as `adce_fence` with `terminate` and B's connection ends, with a FENCED event in the audit log. `?run=stale` fills it. One run, N = 1; the measurements are in `docs/evidence/2026-11-21_f1/`.

**Shredding a key (F3).** Ingests a fresh artefact, stores a synthetic national identifier encrypted under that person's key (the key is in a key store outside PostgreSQL), reads it back as the application role, copies everything PostgreSQL holds about the lineage (a stand-in for a backup), withdraws over HTTP, and shows that the application role reads nothing, nothing decrypts, and the copy with the deployment key is ciphertext only. The last row states the limit: a copy of the key store taken before the withdrawal would decrypt. `?run=shred` fills it. One run, N = 1; the measurements are in `docs/evidence/2026-11-21_f3/`.

**The past, judged (F5).** Ingests a fresh artefact, notes an instant, withdraws it over HTTP, notes a second instant, then runs the same query as the read-only `adce_auditor` with `app.as_of` set to each: rows before the withdrawal, none after. The application role is tried with the same setting and ignores it. A selector then replays the query as of either instant. `?run=asof` fills it. One run, N = 1; instants are whole seconds, so the run waits a few seconds; the measurements are in `docs/evidence/2026-11-21_f5/`.

**Constraint probes (F2).** An attacker as `adce_app` asks whether a row of another lineage that it may not read exists, through a duplicate key, a foreign key, an ON CONFLICT and a blocked delete, each aimed at a hidden row and at nothing. The table shows what it sees in the schema before migration 028 (rebuilt in a rolled-back transaction) and as installed: the answers differ before sealing (ORACLE) and are the same after, except the last probe, deleting a parent that has children the session cannot read, which keeps its one bit. `?run=seal` fills it. One run, N = 1 per cell; the measured accuracy rates are in `docs/evidence/2026-11-21_f2/`.

**Signed ingestion, the verifier, the audit chain.** Accepted and refused documents over HTTP; the verifier proving the installed policy or a chosen mutation, with its counterexample; the audit chain verified, then edited inside a rolled-back owner transaction to show where verification breaks; and, when the anchor store is up, a chain rewritten from the edit onward and a chain with its last three entries deleted, each judged by the chain alone (VALID) and against the signed anchors (BROKEN).

**Measured results and E1.** Read from the committed benchmark summaries and the E1 matrix under `docs/evidence/`; nothing is typed into the page.

**Scale.** People by the state of their current consent, and the same `count(*)` over `app.txn` under each declared purpose, rows visible beside rows that exist. The elapsed time is a single run, not a benchmark. Meant for the large seed; works on either.

**Reset** is a terminal command, not a button: `make seed` (or `make seed-large`).

### The five labels

Every result in "Ask it yourself" carries one label, explaining why the database returned what it did. The label is worked out separately, from consent records the application role is allowed to read. It explains; it does not decide. If it ever disagreed with the database, the page would say so in red.

| Label | Meaning |
|---|---|
| `covered` | The principal's current consent includes this purpose and this table's data category. Rows past their data life are still hidden |
| `not covered by this artefact` | The purpose is known, but this principal's consent does not include it, or does not include this table's data category |
| `unknown purpose` | Not a purpose this organisation has registered. Declaring it is allowed; it simply matches nothing |
| `no purpose declared` | The session stated no purpose, so nothing is visible |
| `no applicable artefact` | The principal has no consent in force: withdrawn, or its time window has ended |

When several reasons apply, the page shows only the first, checking in this order: no purpose declared, unknown purpose, no applicable artefact, not covered. For example, an unknown purpose against the withdrawn principal is labelled `unknown purpose`, although the withdrawal alone would also deny it.

### The principals

| Principal | What makes it interesting |
|---|---|
| `fixture-active@testcm` | Consent in force for LOAN_ASSESSMENT only, covering all four data categories. The baseline |
| `fixture-withdrawn@testcm` | Consent withdrawn. The rows exist; no purpose can see them |
| `fixture-no-loan-details@testcm` | Consent in force covering every data category except loan details: its loan application is hidden, the rest visible |
| `fixture-expired@testcm` | Status still ACTIVE, but the consent window ended in 2025. Excluded by time alone; no clean-up job has run |
| `fixture-past-data-life@testcm` | Consent in force with a 30-day data life, and every row older than that. Covered, yet 0 rows |

### Combinations to try, with expected results

| Purpose | Principal | Query | Label | Result |
|---|---|---|---|---|
| LOAN_ASSESSMENT | active | Join | covered | 1 row |
| CROSS_SELL | active | Join | not covered by this artefact | 0 rows |
| FRAUD_MONITORING | active | Read app.txn | not covered by this artefact | 0 rows |
| NOT_A_PURPOSE | active | Read app.txn | unknown purpose | 0 rows |
| (blank) | active | Read app.txn | no purpose declared | 0 rows |
| LOAN_ASSESSMENT | withdrawn | Read app.txn | no applicable artefact | 0 rows |
| LOAN_ASSESSMENT | expired | Read app.txn | no applicable artefact | 0 rows |
| LOAN_ASSESSMENT | no-loan-details | Read app.loan_application | not covered by this artefact | 0 rows |
| LOAN_ASSESSMENT | no-loan-details | Read app.txn | covered | 39 rows |
| LOAN_ASSESSMENT | past-data-life | Read app.txn | covered | 0 rows |
| LOAN_ASSESSMENT | active | INSERT a customer row | covered | 1 row, rolled back |
| CROSS_SELL | active | INSERT a customer row | not covered by this artefact | refused, SQLSTATE 42501 |
| LOAN_ASSESSMENT | active | UPDATE app.customer | covered | 1 row, rolled back |
| LOAN_ASSESSMENT | active | DELETE from app.txn | covered | 57 rows, rolled back |
| (blank) | active | INSERT a customer row | no purpose declared | refused, SQLSTATE 42501 |
| LOAN_ASSESSMENT | no-loan-details | Join | covered | 2 rows |

These hold on freshly seeded data. After `make demo-withdraw`, the rows for the active principal change; `make seed` restores them.

## 6. Troubleshooting

**Do not run `make up` without network.** It passes `--build`, and Docker asks the image registry about the base image even when every layer is already built, so it fails offline. `make demo` starts the services with `--no-build` and needs no network once the images exist. If the API image has gone missing, rebuild it with network using `docker compose build`.

**"Address in use" from `make demo-ui`.** Another copy of the page server is already listening on port 8765. On Windows, Python's built-in web server used to let a second copy bind the same port, so a stale server could answer silently with old code. The page server now refuses to start instead. Find the old one before stopping it: on Windows, `Get-NetTCPConnection -LocalPort 8765 -State Listen` in PowerShell shows its process id.

**The page does not load at `localhost`.** The server listens on IPv4 only. On some setups `localhost` resolves to the IPv6 address `::1` first, which this server does not answer. Use **http://127.0.0.1:8765**.

**`make seed` says to run `make keys`.** No private key is in the repository; run `make keys` once per clone (section 2).

**A negative control was interrupted.** Run `python demo/demo_mutations.py restore`, or `make demo` to rebuild everything.

## 7. What this demonstration does not show

Updated 2026-11-21 (S5). Signed ingestion, the erasure worker, the verifier and a first benchmark now exist and are shown; what remains outside the demonstration:

- **What the anchors do not cover.** The audit chain is verified by `POST /v1/audit/verify` and `make verify`, and its head is anchored, signed, in a separate MongoDB (`make anchor-watch` runs the timer; withdrawals anchor before they respond). Entries added after the last anchor are covered by the chain alone, and an attacker who controls the database, the anchor store and the signing key can forge both. The timer is a command, not a service the stack starts, and the anchoring overhead on a withdrawal is not measured.
- **Measurements under load.** The results panel shows the preliminary benchmarks: one machine, E2 at idle load and, in a separate harness whose numbers are not comparable, under load, E3 at two data sizes by one client at idle load, medians with min and max. E2 under load covers three load levels and three withdrawal rates, one run per cell; other long-reader fractions and hold times are not measured. E3 arm 3 (no supporting indexes) is stated in the limitations on the panel.
- **Vacuuming erased rows.** The erasure role deletes rows; it cannot run VACUUM, deliberately, so dead tuples are not removed by it and that time is not measured.
- **Some scripted steps write consent state directly.** Steps 5 and 7 and scenario e have the superuser stand in for the Consent Manager, so they need only the database, and say so on screen. The live withdrawal and ingestion panels, `make demo-withdraw` and `make smoke-http` use the signed HTTP route.

## 8. Where the design is documented

The design lives on `main` in `docs/`:
- `PRD.md`, the product requirements document, says what the system must do and for whom. Its numbered requirements (FR for functional, NFR for non-functional) are what other documents cite.
- `ARCHITECTURE.md` describes the parts and how they fit together.
- `DECISIONS.md` records each settled design decision with its reasoning, numbered D1, D2 and so on.
- `POLICY_COMPILER.md` defines the enforcement predicate, its conditions, and the limits of what it covers.

Start with the PRD, then the architecture. Read DECISIONS when you want to know why something is the way it is.
