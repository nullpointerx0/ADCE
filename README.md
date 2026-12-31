# ADCE: Artefact-Driven Consent Enforcement

[![CI](https://github.com/nullpointerx0/ADCE/actions/workflows/ci.yml/badge.svg)](https://github.com/nullpointerx0/ADCE/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![PostgreSQL 16+](https://img.shields.io/badge/PostgreSQL-16%2B-4169E1?logo=postgresql&logoColor=white)

**PostgreSQL that only returns personal data a person has consented to, for the purpose you declare, with every access policy formally proved before it is installed.**

![The same SQL query returns 57 rows for a loan service and none for a marketing dashboard](docs/images/demo_hero.png)

## Why

Consent is usually checked in application code. Every service, report and ad-hoc query has to remember the check, and one that forgets reads data it should not. When someone withdraws consent, it only takes effect once every one of those paths notices.

ADCE moves the check into the database. A signed consent record (an *artefact*) decides which rows exist for a session, whatever application, view or join asks for them.

```sql
BEGIN;
SET LOCAL app.purpose = 'LOAN_ASSESSMENT';
SELECT count(*) FROM app.txn;   -- only rows whose owner consented to loan assessment
COMMIT;

SELECT count(*) FROM app.txn;   -- no purpose declared: 0 rows
```

## How it works

```mermaid
flowchart LR
    CM["Consent Manager<br/>(simulated)"] -- "signed artefact<br/>or withdrawal" --> API["FastAPI<br/>verify signature"]
    API -- "original document" --> MG[("MongoDB<br/>evidence")]
    API -- "verified fields" --> CS

    subgraph PG["PostgreSQL"]
        CS["Consent state"] --> RLS["Forced row-level<br/>security policies"]
        RLS --> DATA["Governed data"]
        CS --> AUD["Hash-chained<br/>audit log"]
    end

    DEF["One policy<br/>definition"] --> Z3{"Z3 proof"}
    Z3 -- "proved: install" --> RLS
    Z3 -- "not proved: roll back" --> X["Counterexample"]
    APP["Applications"] -- "SQL + declared purpose" --> RLS
    CS -- "withdrawn" --> W["Erasure worker"] --> DATA
    CS -- "expired" --> SW["Expiry sweep"] --> DATA
    AUD -- "signed anchors" --> AN[("Separate MongoDB")]
```

- **Enforced in the database.** 28 row-level security policies on four tables, all generated from one definition. RLS is forced, so the table owner is filtered too, and an unknown purpose returns nothing.
- **Formally verified.** The Z3 SMT solver compares the policy text PostgreSQL actually stored with an independent specification. If they differ, the install rolls back and shows a counterexample row.
- **Signed and traceable.** Artefacts are signed over canonical JSON (RFC 8785). The original is kept unmodified, and every decision traces back to it.
- **Withdrawal means deletion.** Withdrawing consent hides the rows from the next query, then the erasure worker physically deletes them. A separate sweep removes expired data. A deployment has to run or schedule both (`make worker`, `make sweep-schedule`).
- **Tamper-evident.** Audit entries are hash-chained, and the chain head is signed and anchored in a separate store.
- **Beyond the basics.** [Bounded staleness, sealed constraint side channels, per-lineage crypto-shredding and "was this access authorised at that time?" queries](docs/history/FEATURES_V2.md).

## Results

| Question | Result |
|---|---|
| Does the verifier catch broken policies? | **20 of 20** implemented mutations detected |
| Can the tested read attacks bypass enforcement? | **120 of 120** attack × role × consent-state cells behaved as specified, with superusers the documented exception |
| How fast does a withdrawal take effect? | **5.1 ms** median until new queries exclude the rows, **29.7 ms** until they are deleted (idle load, N = 39) |
| What does a one-row lookup cost? | **1.00×** the unenforced query at 9,443 rows, **1.12×** at 274,017 rows |
| What does scanning a whole table cost? | **13.7×** at 9,443 rows, **43.4×** at 274,017 rows |

Scans are the main cost: each row read pays one consent lookup. All timings are preliminary, from a single machine. The demo page times a single run and opens new connections, so its figures are higher and not comparable with these medians. Raw data and methodology are in [bench/evidence](bench/evidence) and [EVALUATION.md](docs/evaluation/EVALUATION.md).

## Quick start

You need Git and [Docker](https://www.docker.com/products/docker-desktop/), nothing else.

```sh
git clone https://github.com/nullpointerx0/ADCE.git
cd ADCE
scripts/start.sh        # Windows: scripts\start.bat
```

The first start builds the images and takes several minutes. It then opens the interactive demo at <http://127.0.0.1:8765>, where you can withdraw consent live, break a policy and watch the verifier reject it, or run your own SQL. All data is synthetic.

`scripts/stop.sh` or `scripts\stop.bat` stops it and keeps the data. The demo has no authentication and listens on your machine only. For ports, resets and troubleshooting, see [CONTAINERS.md](docs/guides/CONTAINERS.md).

![Demo: one query under two purposes, a live withdrawal, and the verifier rejecting a broken policy](docs/images/demo.gif)

## Development

With Docker, GNU make and Python 3.11 or later. Use a separate clone from the quick start: that one has its own generated `.env`, which must not be overwritten.

```sh
cp .env.example .env
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
make install keys up migrate seed
make test         # unit, integration and adversarial tests
make verify       # prove the installed policies and run the mutation tests
make bench        # withdrawal and read-overhead benchmarks on the default data
```

[DEVELOPMENT.md](docs/guides/DEVELOPMENT.md) covers database roles, pgAdmin and offline builds. See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## Project layout

```
src/adce/
  ingest/      signature verification, schemas, evidence store
  compiler/    the policy definition and installer
  verifier/    SQL parser, SMT encoding, proofs and mutations
  lifecycle/   erasure, expiry and stale-session workers
  audit/       hash chain and signed anchors
  crypto/      per-lineage keys and crypto-shredding
  seal/        constraint side-channel analyser
  api/         FastAPI application
migrations/    forward-only, checksummed SQL
tests/         unit, integration and adversarial suites
bench/         benchmark harness and recorded results
demo/          interactive demo page and scripts
docker/        images and compose files
scripts/       start and stop the container demo
docs/          design, guides, evaluation and history
```

## Documentation

| Start here | |
|---|---|
| [Overview](docs/OVERVIEW.md) | The whole system in one document |
| [Architecture](docs/design/ARCHITECTURE.md) | Components, request flows and failure modes |
| [Code tour](docs/design/CODE_TOUR.md) | Where each behaviour lives in the code |
| [Design decisions](docs/DECISIONS.md) | What was chosen, what was rejected and why |
| [Status](docs/STATUS.md) | What is built, measured and cut |

The [documentation index](docs/README.md) lists everything else.

## Limitations

- A PostgreSQL superuser bypasses row-level security, so applications must never connect as one.
- The declared purpose is trusted. ADCE guards against forgotten checks, not an application that lies about its purpose.
- A transaction opened before a withdrawal can keep reading for up to its staleness bound, 5 seconds by default.
- Erasure does not reach backups, replicas or the write-ahead log.
- It is a single-node research prototype and makes no claim of legal compliance.

The full list is in [LIMITATIONS.md](docs/LIMITATIONS.md).

## Credits

Designed and developed primarily by [Pranav V](https://github.com/nullpointerx0). ADCE began as a database systems course project with Prateek Khemka and RVS Nikhil.

## License

[MIT](LICENSE). Bundled third-party files keep their own terms: the [demo fonts](demo/ui/fonts/NOTICE.md) and the [RFC 8785 test data](tests/vectors/jcs/SOURCE.md).
