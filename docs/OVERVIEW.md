# ADCE: the complete reference

ADCE (Artefact-Driven Consent Enforcement) is a research prototype that makes PostgreSQL itself decide, row by row, whether a query may see personal data, based on the consent the person gave.

This document is written for a reader who has never seen the project. It assumes you know SQL and relational databases, and nothing else: not the Indian data protection law the project is motivated by, not what a consent artefact is, and none of the names the project has invented. Every such term is explained the first time it appears, and again in the [glossary](#17-glossary).

**How this document was produced, and how far to trust it.**

- It was written on 2026-11-01 from the repository at commit `ff9e6af` on `main`: the code, the migrations, the installed policies and the test suite. It was updated on 2026-11-20 after the Phase 1 documentation sweep; figures marked as measured on that date come from `bench/evidence/2026-11-20_foundation-rebuild/`.
- Where the design documents and the code disagree, it follows the code and says so. [Section 13](#13-what-is-built-and-what-is-not) lists the disagreements found.
- Every number in it was produced by running something against that commit on that date, and the command is named next to the number.
- Anything that is designed but not built is labelled **not built**.

The project makes no claim of legal compliance, and neither does this document. It describes what the database enforces, not what any law requires of a deployment.

> **Status, 2026-11-21 (sprint steps S3 to S5).** Since the 2026-11-20 revision: signed ingestion over HTTP with raw evidence in MongoDB (M2); the seed going through that ingestion (FIXES item 12); withdrawal, the erasure worker and the expiry and data-life sweep (M4); the `adce_ingest` role; the audit hash chain from the first event (its verification endpoints are not built); the signed format frozen; a first, preliminary benchmark of the withdrawal path and the read path (`bench/`, `bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`); and the demo merged into `main` with live verifier, ingestion and withdrawal panels. Sections 2, 4, 7, 8, 13, 14, 15 and 16 were revised for this; section 6, on enforcement itself, did not need to change. Evidence: `bench/evidence/2026-11-21_ingestion-and-lifecycle/` and `bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`.

## Contents

1. [The problem](#1-the-problem)
2. [What ADCE is](#2-what-adce-is)
3. [Prior work](#3-prior-work)
4. [Architecture](#4-architecture)
5. [The data model](#5-the-data-model)
6. [How enforcement works](#6-how-enforcement-works)
7. [Roles and privileges](#7-roles-and-privileges)
8. [The artefact lifecycle](#8-the-artefact-lifecycle)
9. [Signing](#9-signing)
10. [The design decisions](#10-the-design-decisions)
11. [Defects found and fixed](#11-defects-found-and-fixed)
12. [Testing](#12-testing)
13. [What is built and what is not](#13-what-is-built-and-what-is-not)
14. [The demonstration](#14-the-demonstration)
15. [Running it from a clean clone](#15-running-it-from-a-clean-clone)
16. [Limitations](#16-limitations)
17. [Glossary](#17-glossary)

---

## 1. The problem

### Consent, in plain terms

A person (the **data principal**, in the project's vocabulary) gives an organisation (the **data fiduciary**) permission to use their data for stated reasons (**purposes**), covering certain kinds of data (**data categories**), for a stated period. They can withdraw that permission later. The motivating setting, as the project's requirements document (`docs/history/PRD.md`, the PRD) describes it:

- India's Digital Personal Data Protection Act, 2023 (DPDP) requires consent to be purpose-specific and withdrawable.
- Its Rules introduce registered **Consent Managers**: services through which a person gives, reviews and withdraws consent across many organisations from one place.
- PRD section 1 records that the Consent Manager rule takes effect on 13 November 2026.

That is the project's own statement of its motivation. This document does not interpret the Act, and the project treats any legal determination as out of scope (PRD section 7).

A Consent Manager hands the organisation a **consent artefact**: one signed record saying who consented, to which purposes, over which data categories, between which dates, and how long collected data may be kept (its **data life**).

### Why checking consent in application code fails

Inside an organisation, consent is usually checked in application code: in each service, report, dashboard and script that reads the database. PRD section 1 names three consequences.

1. **Any access path that omits the check reads data it should not.** A new report, an analyst's ad hoc query or a forgotten batch job sees everything.
2. **A withdrawal is only effective once every such path has been found and changed.** Withdrawal is as fast as the slowest code path.
3. **There is no reliable way to show afterwards that no query used the data for an unconsented purpose.** The evidence is spread across every application's logic.

A second, subtler problem is that application-side checks hide enforcement bugs. If the database returns everything and each application filters, a filtering bug looks like correct behaviour until someone audits it. The project's working agreement (`CLAUDE.md`) forbids consent checks in application code for exactly this reason.

### The approach

Put the check in the one place every access path must pass through: the database.

- Each row of personal data carries a tag naming the consent it was collected under.
- Each transaction declares its purpose.
- PostgreSQL's **row-level security (RLS)** applies a policy predicate to every row any query touches. RLS is a feature that attaches a boolean condition to a table, which PostgreSQL adds to every query against it.
- A row is returned only if the consent it was collected under is in force and covers the declared purpose.

An application that never mentions consent still gets correctly filtered results. An application that forgets to declare a purpose gets nothing.

---

## 2. What ADCE is

ADCE is a PostgreSQL-based system with three parts:

- **a consent schema** that holds the state of every consent artefact;
- **a governed schema** whose tables carry consent tags on every row;
- **forced row-level security policies** on those tables, rendered from a single Python definition of what an artefact authorises.

MongoDB is part of the design as an evidence store for the original signed documents.

### What the specification says ADCE will do

PRD section 3 lists six capabilities.

1. Receive signed consent artefacts, verify them, and keep the originals as evidence.
2. Compile each artefact into row-level security policies, and prove that the generated policies admit exactly the rows the artefact authorises, for reading and for creating rows.
3. Enforce those policies on every query, with no cooperation from application code.
4. Propagate a withdrawal transactionally into query exclusion, and then into physical erasure.
5. Record every consent event in a tamper-evident log.
6. Measure the lifecycle: withdrawal to exclusion, withdrawal to erasure, and the query cost of enforcement.

As of 2026-11-21: items 1, 3 and 4 are built, item 2 is built in its verification form (one generic policy per table, proved; see below), item 5 is built (the hash chain is written from the first event and verified by `POST /v1/audit/verify` and `make verify`; its head is anchored, signed, in a separate MongoDB that the application can only insert into), and item 6 has preliminary measurements: at one client and idle load, and under load at three load levels and three withdrawal rates. [Section 13](#13-what-is-built-and-what-is-not) has the detail.

### The two claimed contributions: the first is built, the second is measured in a preliminary run

The project claims two things that the prior work it cites does not do (PRD section 2, `README.md`).

> **Contribution 1, built 2026-11-20: generated policies with machine-checked faithfulness.** An SMT solver, Z3, proves that every installed policy admits exactly the rows the specification permits. An SMT solver is a program that decides whether a logical formula can be satisfied. The proof covers reading and creating rows separately, plus the erasure role's policies, and is made on the policy text PostgreSQL stores, read back after installation. A mutation suite shows that the prover catches deliberately broken policies: all 18 implemented mutations are detected, and 5 more wait for unbuilt features. The policies are generic, one per table and command, rather than one per artefact, so the proof holds for every artefact the schema allows.
>
> **Contribution 2, measured in a preliminary run, 2026-11-21: the withdrawal path.** How long from a withdrawal arriving until queries stop returning the data, and until the data is physically erased. Prior work measures the cost of reading through consent checks; this measures the delay of revoking them. The first run (`bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`, 39 warm runs, one client, idle load) gives a median of 0.0051 s from the withdrawal commit to the first new query returning zero rows, and 0.0297 s to the rows being deleted and committed. Its main finding is qualitative: erased means no transaction starting after the deletion can see the rows; a REPEATABLE READ transaction opened before the withdrawal still reads them until it ends, and did so in all 39 runs. The "under load" part of the question is not measured.

What exists today, and what does not:

| Part | Status |
|---|---|
| `src/adce/compiler/semantics.py` | **Built.** The single written definition of what an artefact authorises |
| `src/adce/compiler/install.py` | **Built.** Renders that definition into SQL and installs it as RLS policies |
| `src/adce/verifier/` | **Built (Phase 2).** Parses the stored policy text, encodes it in SMT, proves it against `spec.py`, decodes counterexamples, runs the mutation suite |
| Z3 | **Built in.** `z3-solver==5.3.3.0`, pinned in `pyproject.toml` |
| Benchmark harness | **Built (S4), preliminary results.** `bench/` (`make bench`): E2 withdrawal path and E3 read overhead at one client and idle load; a separate E2 harness under three load levels and three withdrawal rates (`bench.e2_load`), whose numbers are not comparable with the idle run's; E3 arms 3 and the large seed; E3 arm 4 is not measured |

`make migrate` installs the policies, reads them back from `pg_policy`, proves them, and commits only if all are FAITHFUL. On 2026-11-20 it printed:

```
verified 28 policies FAITHFUL with z3 5.3.3 (about 0.3 s of solver time; 24 before F5 added the auditor's four)
```

`curl localhost:8000/v1/health` then returned `"verifiedPolicies":24,"unverifiedPolicies":0,"failedVerifications":0` (`bench/evidence/2026-11-20_policy-verification/`).

**"Compiler" is aspirational wording in another respect too.** Nothing reads an individual artefact and produces a policy for it. The installed policy is one generic predicate per table, parameterised by artefact state read at query time. The design chooses this deliberately (`docs/design/POLICY_COMPILER.md` section 4), because per-artefact policies would mean DDL on every arrival and thousands of predicates per query. "Compiling an artefact into a policy" in PRD section 3 should therefore be read as "deriving the one generic policy from one definition of artefact semantics".

---

## 3. Prior work

The project does not claim the field is empty. The PRD says so in as many words: "State this accurately. Do not claim the field is empty."

**Status of the literature check: not done.** The roadmap's first milestone, M0, is a structured search of the literature and a dated log (`docs/history/M0_GAP_LOG.md`). The log exists only as a skeleton for the author's reading (2026-11-21): one exact claim per contribution, the six sources the docs name, and every entry marked unverified. Every description of prior work below is therefore the project's own summary, taken from PRD section 2 and `docs/history/FEATURES_V2.md`. None has been re-checked against the papers for this document.

| Work | What the project's documents say it does |
|---|---|
| Konstantinidis, Holt, Chapman, *Enabling Personal Consent in Databases*, PVLDB 15(2), 2021 | Formalises consent constraints and computes consent-abiding answers by query rewriting. Implemented on PostgreSQL and evaluated on TPC-H and ICU data. The PRD calls it "the closest existing work" |
| *Compliance in Databases: A Study of Structural Policies and Query Optimization*, arXiv 2604.15861, 2026 (the "compliance-policy study") | A policy grammar for content-based compliance policies, and an analysis of how they interact with query planning, covering PostgreSQL row-level security |
| *Sieve*, arXiv 2511.14629, 2025 | Scalable fine-grained access control enforced by query rewriting, with caching and policy selection by query context, including purpose. FEATURES_V2 notes that its caching trades read speed for staleness, which the paper itself acknowledges |
| Agrawal et al., *Hippocratic Databases*, VLDB 2002; Byun and Li, *Purpose Based Access Control*, VLDB Journal 17(4), 2008 | Where purpose comes from as a database concept |
| Shastri et al., *GDPRbench*, PVLDB 13(7), 2020 | The cost of retrofitting databases for data-protection obligations |

**Where ADCE claims to sit.** PRD section 2 states what none of the cited works do:

- generate enforcement policies from signed consent artefacts;
- machine-check that a generated policy faithfully represents its artefact;
- measure the withdrawal path rather than the read path.

Those are the two contributions of [section 2](#2-what-adce-is), and neither is built. Until milestone M0 is done, this positioning is a claim to be checked, not an established gap.

`docs/DECISIONS.md` D5 fixes, in advance, what happens if the literature check goes badly:

- an adverse finding on contribution 1 rescopes it to its verification half;
- an adverse finding on contribution 2 pauses the build.

---

## 4. Architecture

### Components

The diagram shows every component in the design. Solid boxes exist in the repository today; the dashed box is designed and not built, with the milestone that would build it. **Milestones** are numbered M0 to M8; [section 13](#13-what-is-built-and-what-is-not) defines them.

```mermaid
flowchart LR
    CM["Consent Manager<br/>(simulated)"]
    subgraph ING["Ingestion service, FastAPI, as adce_ingest"]
        API["POST /v1/artefacts<br/>POST /v1/artefacts/{id}/withdraw"]
        SIG["Signature verifier<br/>src/adce/ingest/signing.py"]
    end
    MONGO[("MongoDB<br/>artefacts_raw, cm_messages")]
    subgraph PG["PostgreSQL 17"]
        CON["consent schema<br/>artefact state"]
        GOV["app schema<br/>governed tables"]
        POL["RLS policies<br/>24, forced"]
        AUD["Audit hash chain<br/>written from the first event"]
        AVER["Chain verification<br/>(M5, not built)"]
    end
    WORK["Erasure worker<br/>Python, adce_lifecycle,<br/>pepper from the environment"]
    SWEEP["Expiry and data-life sweep<br/>consent.lifecycle_sweep(),<br/>pg_cron or make sweep"]
    INST["Policy installer<br/>semantics.py + install.py"]
    VER["Z3 verifier<br/>reads pg_policy, proves vs spec"]
    APPS["Applications, reports,<br/>dashboards, psql"]

    CM -- "signed JSON over HTTP" --> API
    API --> SIG
    SIG -- "raw bytes first" --> MONGO
    SIG -- "then projection" --> CON
    CON -- "every event" --> AUD
    INST -- "CREATE POLICY at deploy time" --> POL
    VER -- "gates: installs only FAITHFUL" --> INST
    POL -- "filters every row of" --> GOV
    POL -- "reads" --> CON
    WORK -- "DELETE through its own policy" --> GOV
    SWEEP -- "DELETE rows past expiry or data life" --> GOV
    APPS -- "SQL as adce_app,<br/>SET LOCAL app.purpose" --> GOV

    classDef notbuilt stroke-dasharray: 5 5
    class AVER notbuilt
```

Read the diagram from the right. Applications connect **directly** to PostgreSQL, not through any ADCE service. This is the central architectural choice. `docs/design/ARCHITECTURE.md` section 7 rejects both a middleware proxy and an application-side consent library: a proxy can be bypassed by connecting directly, and a library would mask enforcement bugs.

On every query, the RLS policies on the governed tables read the consent schema and filter rows. The policies themselves are installed once, at deployment time, by the installer, which proves them first.

The left half of the diagram is the ingestion path, built in Phase 3 (2026-11-21):

1. a Consent Manager posts a signed document over HTTP;
2. the verifier checks it, before anything is stored;
3. the raw bytes go to MongoDB first;
4. the verified fields are then projected into the consent schema by the `adce_ingest` role, in one transaction with the audit event.

The seed goes through the same route, in process (FIXES item 12). A withdrawal sets the artefact `WITHDRAWN`, records the event and queues an erasure task in one transaction; the Python erasure worker later deletes the lineage's governed rows. It is a separate process because it holds the erasure pepper, which is never stored in the database (decision D5).

### What each component is for

| Component | Responsibility | Why here and not elsewhere | Status |
|---|---|---|---|
| Ingestion service | Receive, verify, store, project | Verification needs cryptography libraries and must fail before any database write | Built (M2): artefact and withdrawal routes, raw-artefact read, health |
| MongoDB `artefacts_raw`, `cm_messages` | Keep the exact signed bytes; keep refused documents for diagnosis | The signature verifies only over the unaltered document, and the format will change when an official standard arrives | Built. Refusals truncated to 16 KiB, at most 60 per minute per source |
| Consent schema | Normalised artefact state | Enforcement predicates must be indexable and joinable | Built |
| Governed schema | The personal data, tagged | The tag on the row is what the policy matches | Built, 4 tables |
| `semantics.py` | The one definition of what an artefact authorises | If the compiler and verifier were written separately they could share a misunderstanding | Built |
| `install.py` | Render, install and prove policies | Policies change only on deployment, not per artefact | Built; refuses any set that does not prove FAITHFUL |
| Verifier (Z3) | Prove each policy matches the semantics | Generation without proof is unverified code generation | Built (Phase 2) |
| RLS policies | Filter every query | The only enforcement point no access path can avoid | Built, 28 policies (four are the auditor's) |
| Erasure worker | Delete a withdrawn lineage's governed rows, children first; pseudonymise the handle; record `ERASED` | Holds the pepper, which must not be in the database | Built (M4), `make worker` |
| Expiry and data-life sweep | Delete rows past their artefact's window or data life | Expiry has no requester, so it must run on a schedule | Built (M4), `make sweep`; `make sweep-schedule` puts it on pg_cron as `adce_lifecycle`. The seed does not schedule it, because it would erase the seed's own expired fixtures |
| Audit chain | Tamper-evident history | To show afterwards what happened | Half built: a trigger chains every `consent_event` by SHA-256 from the first event. Verifying the chain (endpoint and `make verify`) is M5, not built |

### Deployment

`docker-compose.yml` defines three services, all with exact versions:

- `postgres`: a custom image built from `postgres:17.2`, with pg_cron `1.6.8-1.pgdg12+2` and pgcrypto;
- `mongo`: `mongo:7.0.14`;
- `api`: built from `python:3.12.7-slim`, serving health, artefact ingestion, withdrawal and artefact reads. The image was rebuilt on 2026-11-21 for the HTTP smoke test (`make smoke-http`, 7 of 7 checks passing, `demo/recordings/smoke_http.txt`).

The postgres image is tagged `17.2`, but the running server reports 17.11: installing pg_cron from the PGDG repository upgrades the server package (DECISIONS.md, scope note on the server version).

PostgreSQL runs with `log_statement=none`. This matters for a planned feature that would pass a secret in a `SET LOCAL` statement (decision D5).

---

## 5. The data model

The schema is created by 25 forward-only migrations in `migrations/` (`make migrate` printed 25 `applied` lines on an empty database on 2026-11-21). The tables split into two sides:

- the **consent side** (schema `consent`, 14 tables), which records what people agreed to;
- the **governed side** (schema `app`, 4 tables), which holds a reference lending application's personal data.

### The consent side

```mermaid
erDiagram
    data_principal ||--o{ consent_artefact : "gives"
    consent_manager ||--o{ consent_artefact : "issues and signs"
    data_fiduciary ||--o{ consent_artefact : "is granted"
    consent_artefact ||--o{ artefact_purpose : "covers"
    consent_artefact ||--o{ artefact_category : "covers"
    purpose ||--o{ artefact_purpose : ""
    data_category ||--o{ artefact_category : ""
    data_category ||--o{ table_category : "is the category of"
    consent_artefact |o--o| consent_artefact : "supersedes"

    consent_artefact {
        uuid artefact_id PK
        uuid lineage_id "root of the supersession chain"
        uuid supersedes_id FK
        artefact_status status "ACTIVE WITHDRAWN EXPIRED SUPERSEDED"
        timestamptz consent_start
        timestamptz consent_expiry
        int data_life_days "1 to 36500"
        text source_doc_id "MongoDB id of the evidence"
        char64 content_digest
    }
    data_principal {
        uuid principal_id PK
        text cm_handle UK
    }
    consent_manager {
        uuid cm_id PK
        text public_key_pem
        text sig_alg "RS256 or ES256"
        timestamptz key_valid_from
        timestamptz key_valid_to
    }
    table_category {
        text schema_name PK
        text table_name PK
        text category_code FK
    }
```

**`consent_artefact`** is the projected state of one signed artefact. The columns that matter for enforcement are:

- `status`, an enum of `ACTIVE`, `WITHDRAWN`, `EXPIRED` and `SUPERSEDED`;
- `consent_start` and `consent_expiry`, the window during which the consent is in force;
- `data_life_days`, how long after collection a row may still be used;
- `lineage_id`.

The purposes and categories it covers are many-to-many, resolved into `artefact_purpose` and `artefact_category`, so the enforcement test is an indexed equality rather than string matching.

**Lineage** (decision D4). When a person changes their consent, the Consent Manager issues a new artefact that **supersedes** the old one. Every artefact in such a chain shares one `lineage_id`: the id of the chain's first artefact.

- A trigger, `consent_artefact_lineage` (migration 007), derives the value, rejects a supplied value that disagrees, and makes `lineage_id` and `supersedes_id` immutable.
- A partial unique index, `consent_artefact_one_active_per_lineage`, allows at most one `ACTIVE` artefact per lineage. It is also the index the policy probes. Its `INCLUDE` columns let that probe be answered from the index alone.

**`table_category`** (decision D2, migration 016) maps each governed table to one data category:

| Table | Category |
|---|---|
| `app.customer` | `CONTACT_DETAILS` |
| `app.account` | `ACCOUNT_DETAILS` |
| `app.txn` | `BANK_TRANSACTIONS` |
| `app.loan_application` | `LOAN_DETAILS` |

Policies do not read this table at run time. The installer reads it once and writes each table's category into that table's policy as a literal.

The remaining consent tables exist but nothing writes to them yet:

- `consent_event`, the planned audit log;
- `erasure_task`, the planned erasure queue;
- `processing_log`, the planned minimal record kept after erasure;
- `policy_version` and `verification_result`, the planned compiler and verifier records.

### The governed side

```mermaid
erDiagram
    customer ||--o{ account : "holds"
    account ||--o{ txn : "records"
    customer ||--o{ loan_application : "submits"
    consent_artefact ||--o{ customer : "tags"
    consent_artefact ||--o{ account : "tags"
    consent_artefact ||--o{ txn : "tags"
    consent_artefact ||--o{ loan_application : "tags"

    txn {
        bigint txn_id PK
        bigint account_id FK
        numeric amount
        timestamptz txn_time
        text merchant_category
        uuid artefact_id FK "evidence tag"
        uuid lineage_id FK "enforcement tag"
        timestamptz collected_at "drives data life"
    }
    consent_artefact {
        uuid artefact_id PK
        uuid lineage_id
    }
```

Every governed table has the same three consent columns as `app.txn` above.

- **`artefact_id`, the evidence tag.** It records which artefact authorised collecting this row, and supersession never changes it.
- **`lineage_id`, the enforcement tag.** It is what the policy matches.
- **`collected_at`.** Data life is measured per row from this value, so data collected over months under one long-lived consent expires row by row.

A composite foreign key, `(artefact_id, lineage_id)`, references the artefact row so the two tags cannot disagree. It is declared `ON DELETE NO ACTION` (migration 008), never `CASCADE`. A cascade would delete personal data whenever an artefact row was deleted: an erasure path outside every policy.

Every governed table also has:

- an index on `(lineage_id, collected_at)` for the enforcement path;
- an index on `(artefact_id, collected_at)` for joins to the evidence;
- a check that `collected_at` is finite and before `10000-01-01` (migration 015).

### Why the enforcement tag lives on the row

`docs/design/DATA_MODEL.md` section 6 records two deliberate departures from third normal form. This is the first.

The tag could live in a mapping table. But the policy predicate runs once per row on every query, so a side table would add a join inside a predicate evaluated per row. Storing `lineage_id` is a further departure, since it is derivable from `artefact_id`. The composite foreign key keeps the two consistent.

The tag is also what makes supersession cheap. Rows are matched by lineage, so a new artefact in the lineage changes which purposes cover those rows **without rewriting a single row**. The alternative, re-tagging rows on every supersession, was rejected in decision D4. It would take row locks across a principal's data inside the supersession transaction, and it would destroy the evidence of which artefact authorised collection.

The second departure is that each artefact exists twice:

- the signed original in MongoDB, as evidence;
- the projection in PostgreSQL, as working state.

They are linked by `source_doc_id` and `content_digest`, so a projection can be checked against its original. Since the seed goes through ingestion (FIXES item 12, 2026-11-21), every seeded artefact has its signed original in MongoDB too.

### Measured contents after `make seed`

`make seed` loads synthetic data generated from seed 20261005, anchored at 2026-10-05. Its output on `main`:

| Table | Rows |
|---|---|
| `consent.consent_manager` | 2 |
| `consent.data_fiduciary` | 1 |
| `consent.purpose` | 3 |
| `consent.data_principal` | 206 |
| `consent.consent_artefact` | 207 |
| `consent.artefact_purpose` | 397 |
| `consent.artefact_category` | 726 |
| `app.customer` | 206 |
| `app.account` | 417 |
| `app.txn` | 9,443 |
| `app.loan_application` | 51 |
| `consent.consent_event` | 224 (207 GRANTED, 16 WITHDRAWN, 1 SUPERSEDED) |
| `consent.erasure_task` | 16 pending |

The seed also reports a fingerprint, a sha256 over every generated value: `23e5968b…bfa1c83` on 2026-11-21 (measured twice, identical). It changed on 2026-11-21 when principal ids began to be derived from the handle, as ingestion derives them, which shifted the seeded random generator and so the generated rows; the counts above are from that run. MongoDB holds 223 raw documents (207 artefacts, 16 withdrawals), and every artefact's `source_doc_id` is its evidence id (`bench/evidence/2026-11-21_ingestion-and-lifecycle/evidence_counts.txt`).

The data consists of 200 generated principals, plus six **fixture principals** at fixed handles, each in one interesting state:

| Handle | State |
|---|---|
| `fixture-active@testcm` | Active, `LOAN_ASSESSMENT` only |
| `fixture-withdrawn@testcm` | Withdrawn |
| `fixture-expired@testcm` | Window ended; status still `ACTIVE`, since no sweep runs |
| `fixture-past-data-life@testcm` | In window, but rows older than a 30-day data life |
| `fixture-superseded@testcm` | Two artefacts in one lineage, narrowed from two purposes to one |
| `fixture-no-loan-details@testcm` | Called **F6** after its row in the test plan: active, every category except `LOAN_DETAILS` |

All names and phone numbers are generated placeholders. There is no real personal data anywhere in the project.

---

## 6. How enforcement works

### The session purpose

An application declares why it is reading, once per transaction:

```sql
BEGIN;
SET LOCAL app.purpose = 'LOAN_ASSESSMENT';
SELECT ... FROM app.txn ...;      -- ordinary SQL, no consent logic
COMMIT;
```

`app.purpose` is a custom setting. `SET LOCAL` scopes it to the current transaction: at commit or rollback it is gone. This matters with connection pooling, where a purpose that outlived its transaction would leak into the next request on the same connection (CLAUDE.md invariant 4).

`src/adce/db/session.py` provides `purpose_session(dsn, purpose)` and a pooled variant. Both:

- refuse to open a connection without a purpose;
- check the code against `[A-Z_]{1,64}`;
- quote it with `psycopg.sql.Literal`, because `SET` takes no bind parameters.

They deliberately do not check the code against the registered purposes. An unknown purpose must be declarable and then return nothing (PRD FR3.4). The helper is a convenience, not the security boundary: a client that skips it and declares nothing still gets zero rows.

### What happens on a query

```mermaid
sequenceDiagram
    participant App as Application as adce_app
    participant PG as PostgreSQL executor
    participant Pol as RLS policy on app.txn
    participant Con as consent schema
    App->>PG: BEGIN, then SET LOCAL app.purpose = 'LOAN_ASSESSMENT'
    App->>PG: SELECT * FROM app.txn WHERE account_id = 42
    loop for every candidate row
        PG->>Pol: evaluate txn_consent USING clause on the row
        Pol->>Con: probe the ACTIVE artefact of the row's lineage
        Con-->>Pol: window, data life, purposes, categories
        Pol-->>PG: true keeps the row, false drops it
    end
    PG-->>App: only the rows the policy kept
    Note over App,PG: The application is not told that rows were dropped, or how many.
    App->>PG: COMMIT clears app.purpose
```

The policy is added to the query by PostgreSQL itself, for every query against the table: direct reads, joins and subqueries. Through a view it depends on the view: a plain PostgreSQL view applies the policies as the view's *owner*, while a `security_invoker` view applies them as the caller. Access through views is not yet tested (attack B2, [section 12](#12-testing)). The application never sees the dropped rows, never learns their number, and gets no error. The design's reasons are in ARCHITECTURE section 3.3.

### Forced row-level security

Every governed table has RLS **enabled and forced**:

```sql
ALTER TABLE app.txn ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.txn FORCE ROW LEVEL SECURITY;
```

PostgreSQL exempts a table's owner from its policies unless RLS is forced. Without `FORCE`, the owning role would silently read everything. The live catalog confirms that all four governed tables have `relrowsecurity` and `relforcerowsecurity` set, and invariant check 1 tests it.

Forcing does not bind a superuser, which ignores RLS entirely. That is a limitation ([section 16](#16-limitations)). It is also why the role that owns the tables, `adce_owner`, is deliberately not a superuser.

### The six conditions

A row `r` is visible to a session that declared purpose `p` when there exists an artefact `a` such that all six of these hold at time `t`, the moment of evaluation:

| # | Condition | SQL fragment, as rendered |
|---|---|---|
| 1 | The row belongs to the artefact's lineage | `a.lineage_id = app.txn.lineage_id` |
| 2 | The artefact is active | `a.status = 'ACTIVE'` |
| 3 | `t` is inside the consent window | `clock_timestamp() >= a.consent_start AND clock_timestamp() < a.consent_expiry` |
| 4 | The declared purpose is one the artefact covers | `ap.purpose_code = current_setting('app.purpose', true)` |
| 5 | The row is within its data life | `app.txn.collected_at + make_interval(days => a.data_life_days) > clock_timestamp()` |
| 6 | The table's category is one the artefact covers | `EXISTS (SELECT 1 FROM consent.artefact_category ac WHERE ac.artefact_id = a.artefact_id AND ac.category_code = 'BANK_TRANSACTIONS')` |

These six are written once, in `src/adce/compiler/semantics.py`, as the `Condition` enum and its SQL renderer. The installed `SELECT` policy on `app.txn` is exactly this text, as the installer renders it:

```sql
EXISTS (SELECT 1 FROM consent.consent_artefact a
        JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id
        WHERE (a.lineage_id = app.txn.lineage_id)
          AND (a.status = 'ACTIVE')
          AND (clock_timestamp() >= a.consent_start AND clock_timestamp() < a.consent_expiry)
          AND (ap.purpose_code = current_setting('app.purpose', true))
          AND (app.txn.collected_at + make_interval(days => a.data_life_days) > clock_timestamp())
          AND (EXISTS (SELECT 1 FROM consent.artefact_category ac
                       WHERE ac.artefact_id = a.artefact_id
                         AND ac.category_code = 'BANK_TRANSACTIONS')))
```

Line breaks have been added here for reading; the installed text is one line. A test (`test_installed_policies_match_semantics`) fails if any installed policy differs from the rendering. Another (`test_predicate_text_exists_only_in_semantics`) fails if predicate text appears anywhere else in `src/` or `migrations/`. The one allowed exception is migration 005, which holds the original hand-written policies that the installer drops.

Three details carry weight:

- **The time function is `clock_timestamp()`, not `now()`.** Decision D7 explains why. `now()` is fixed at the start of the transaction, so an artefact expiring during a long transaction would keep authorising reads. `clock_timestamp()` is volatile, so the planner cannot fold it to a constant.
- **Condition 6 is half static.** The table's category is fixed and written in as a literal. The artefact's category set can change, so it is a run-time `EXISTS`, served by the primary key of `artefact_category`.
- **Lineage plus "at most one `ACTIVE` per lineage"** turns the existential into a lookup of that lineage's single active artefact.

### Fail closed

An undeclared or unknown purpose yields zero rows and no error (PRD FR3.4, CLAUDE.md invariant 1). This works without any special code:

- `current_setting('app.purpose', true)` returns `NULL` when the setting was never set, and `NULL = anything` is never true.
- On a reused connection, after a `SET LOCAL` has ended, the setting reads back as the empty string. `consent.purpose` has a `CHECK (purpose_code <> '')`, so no purpose can match it.
- An unregistered code matches no row of `artefact_purpose`.

Measured on the seeded database on 2026-11-01, connecting as `adce_app`. The counts depend on the wall clock, because data life and windows are evaluated at query time, so they will drift.

| Declared purpose | `app.txn` rows visible (of 9,396) |
|---|---|
| `LOAN_ASSESSMENT` | 4,407 |
| `CROSS_SELL` | 4,265 |
| `FRAUD_MONITORING` | 4,206 |
| `NOT_A_PURPOSE` (unregistered) | 0 |
| none declared | 0 |

### The policy as one conjunction

The six conditions are one boolean conjunction. PostgreSQL evaluates it per row, in whatever order the planner chooses. There is no "first failing condition", and the database never reports which condition hid a row.

```mermaid
flowchart LR
    R["candidate row r<br/>declared purpose p<br/>time t = clock_timestamp()"] --> X{"exists artefact a with<br/>1 lineage matches<br/>2 status ACTIVE<br/>3 t in window<br/>4 p in purposes of a<br/>5 within data life<br/>6 table category in categories of a"}
    X -- "all six hold" --> V["row returned"]
    X -- "any fails, or p is NULL or empty" --> H["row silently omitted"]
```

### The five outcome labels on the demo page

The demonstration page ([section 14](#14-the-demonstration)) explains each result with one of five labels. They are produced by separate Python code (`demo/ui/query.py`), which reads the consent tables the application role can see. **The labels explain; they do not decide.**

- The labels and the conditions do not map one to one. `COVERED` still hides rows past their data life (condition 5), and both condition 4 and condition 6 failures are labelled `NOT_COVERED`.
- When several reasons apply, the page shows the first one in the order below.
- If the label and the database disagree, the page flags it in red.

```mermaid
flowchart TD
    S["purpose p, principal, table"] --> A{"p declared?"}
    A -- "no" --> L1["NO_PURPOSE"]
    A -- "yes" --> B{"p registered in consent.purpose?"}
    B -- "no" --> L2["UNKNOWN_PURPOSE"]
    B -- "yes" --> C{"principal has an ACTIVE artefact<br/>with t inside its window?<br/>conditions 2 and 3"}
    C -- "no" --> L3["NO_APPLICABLE_ARTEFACT"]
    C -- "yes" --> D{"artefact covers p?<br/>condition 4"}
    D -- "no" --> L4["NOT_COVERED"]
    D -- "yes" --> E{"artefact covers the table's category?<br/>condition 6"}
    E -- "no" --> L4
    E -- "yes" --> L5["COVERED<br/>rows past data life still hidden, condition 5"]
```

### Writes, and the separate create predicate

RLS also governs writes. Each governed table carries four policies for `adce_app`. All four are rendered from the same module.

| Policy | Command | Clause | Predicate |
|---|---|---|---|
| `<table>_consent` | `SELECT` | `USING` | **authorises_read**: conditions 1 to 6 |
| `<table>_app_insert` | `INSERT` | `WITH CHECK` | **authorises_create**: conditions 1 to 6, plus condition 7 |
| `<table>_app_update` | `UPDATE` | `USING` and `WITH CHECK` | authorises_read on both the old and the new row |
| `<table>_app_delete` | `DELETE` | `USING` | authorises_read |

**Condition 7**, insert only, is `a.artefact_id = app.txn.artefact_id`. Combined with conditions 1 and 2, it says that a new row's evidence tag must name the lineage's *current* active artefact.

It applies to inserts only. Rows collected before a supersession legitimately name the artefact that was later superseded, and applying condition 7 to `UPDATE` would block all maintenance of those rows. The design's mutation catalogue (POLICY_COMPILER section 7) lists exactly that wrong choice as mutation M17.

So a session can insert, change or delete only rows in a lineage its declared purpose can read. In practice:

- a refused insert fails with `new row violates row-level security policy` (SQLSTATE `42501`, PostgreSQL's "insufficient privilege");
- an `UPDATE` or `DELETE` aimed at invisible rows affects zero rows;
- `UPDATE` checks both clauses, so it cannot move a row from a visible lineage into an invisible one.

Two policies on each table belong to the lifecycle role ([section 7](#7-roles-and-privileges)), with the **erasable** predicate. That predicate is the negation of conditions 1, 2, 3, 5 and 6, with the purpose condition removed: no purpose can read this row.

The total is six policies per table and 24 in all. `SELECT count(*) FROM pg_policies WHERE schemaname = 'app'` returned 24.

---

## 7. Roles and privileges

### The roles

The database has five roles that matter. Three more are specified for features that are not built. `docs/history/FIXES.md` item 14 speaks of "five roles": `adce_owner`, `adce_app`, `adce_lifecycle`, `adce_fence` and `adce_auditor`. Two of those do not exist. The table shows every role in the design and whether `pg_roles` contains it.

| Role | In the database | Superuser | Bypasses RLS | May | May not |
|---|---|---|---|---|---|
| `postgres` | yes | yes | yes, always | Bootstrap the container, load the seed, act as the superuser in tests | Be used by applications. It is unfiltered, which is why nothing in the design depends on it |
| `adce_owner` | yes | no | no | Own both schemas and the database, run migrations, install policies. The only role holding `set_config` (needed to restore a `pg_dump`) and `UPDATE`/`DELETE` on the audit table | Read any governed row: it is filtered by forced RLS and no policy names it, so it sees zero rows. Never used by an application |
| `adce_app` | yes | no | no | Connect, `SELECT` all consent tables, read and write governed rows through its four policies | Own anything; create functions, schemas or temporary objects; call `set_config`; turn RLS off; create or drop policies; change consent state; write, update or delete audit rows (`INSERT` revoked by migration 021); write the frozen columns below |
| `adce_lifecycle` | yes | no | no | `DELETE` governed rows its erasable policy admits, reading only each row's key, `lineage_id` and `collected_at`; read the consent columns its predicate needs; read `data_principal.principal_id` and `cm_handle` and update `cm_handle`, to pseudonymise it (decision D5, amended 2026-11-21); run `consent.lifecycle_sweep()`; use the pg_cron schema | Read any personal-data column or any other `data_principal` column; read `table_category` or the audit log; `INSERT` or `UPDATE` governed rows; see any row a purpose can still read; run VACUUM (it neither owns nor maintains the tables, deliberately) |
| `adce_ingest` | yes | no | no | Read the signing registry and reference data; read and insert principals, artefacts and their purpose and category rows; update only `consent_artefact.status`; insert audit events and erasure tasks (migration 022) | Touch schema `app`; update anything else; call `set_config`; read or change the audit log beyond inserting |
| `adce_fence` | **yes**, feature F1 (migration 027) | no | no | Cancels or terminates `adce_app` sessions whose snapshot predates a withdrawal; no access to any governed or consent table; `pg_signal_backend` and `pg_read_all_stats` granted by `make migrate` as the bootstrap superuser | |
| `adce_auditor` | **no**, feature F5 | | | Designed to read as of a past instant, read-only | |
| `adce_constraint` | **no**, feature F2 | | | Designed to own sealed-constraint trigger functions | |

The five existing roles were measured with `SELECT rolname, rolsuper, rolbypassrls FROM pg_roles`: only `postgres` has either flag. `adce_owner` has `CREATEROLE`, given by the bootstrap so that migrations can create the runtime roles.

```mermaid
flowchart LR
    SU["postgres<br/>superuser"] -- "unfiltered: documented limitation" --> GOV[("governed rows")]
    OW["adce_owner<br/>owns schema"] -- "forced RLS, no policy: sees 0 rows" --> GOV
    AP["adce_app"] -- "read, insert, update, delete<br/>only under a covering purpose" --> GOV
    LC["adce_lifecycle"] -- "delete only rows no purpose can read<br/>sees key, lineage_id, collected_at only" --> GOV
```

### Column-level restrictions, and why

Table-level grants are replaced by column grants in three places. Each closes a specific hole ([section 11](#11-defects-found-and-fixed) tells the stories):

| Restriction | Migration | Why |
|---|---|---|
| `adce_app` cannot `UPDATE` `artefact_id`, `lineage_id` or `collected_at` | 009 | Moving tags would rewrite the evidence of what authorised collection. Moving `collected_at` forward would revive rows past their data life, and the `WITH CHECK` would pass because the row is visible under the new value |
| `adce_app` cannot `INSERT` `collected_at`: the column default always applies | 018 | A future `collected_at` would keep a row inside its data life for as long as the application liked |
| `adce_lifecycle` may `SELECT` only each governed table's primary key, `lineage_id` and `collected_at` | 010 | PostgreSQL applies `SELECT` policies to a `DELETE` whose `WHERE` reads a column, so the erasure role needs some read access. With only these columns, even a wrong `SELECT` policy exposes no personal data |
| `adce_lifecycle` may read only six columns of `consent_artefact`, plus `artefact_purpose`, `artefact_category` and `erasure_task`; on `data_principal` only `principal_id` and `cm_handle` (and update `cm_handle`); nothing on `table_category` | 012, 019, 024 | What the role does not need it does not hold. It needs the handle only to replace it with a keyed digest at erasure; invariant tests pin the exact column list |

Invariant check 12 tests the `adce_app` freezes. The lifecycle column scopes are tested by `test_lifecycle_reads_only_targeting_columns`, `test_lifecycle_reads_only_its_predicate_inputs_in_consent` and `test_lifecycle_has_no_access_to_principals`.

**One privilege worth knowing about.** `adce_app` holds `SELECT` on every consent table, and no consent table has RLS. The application can therefore read every principal's handle and every artefact's metadata, unfiltered. Consent metadata is not governed data in this design.

---

## 8. The artefact lifecycle

### States

The enum `consent.artefact_status` has four values. The diagram also shows where erasure fits, though **erasure is not a status**. Under decision D5, erasure deletes the governed rows and records an `ERASED` event. The artefact row itself is kept as evidence.

```mermaid
stateDiagram-v2
    [*] --> ACTIVE : verified and projected by ingestion (M2)
    ACTIVE --> SUPERSEDED : a successor in the same lineage becomes ACTIVE
    ACTIVE --> WITHDRAWN : signed withdrawal over HTTP (M4)
    ACTIVE --> EXPIRED : not set by anything; time alone excludes it
    WITHDRAWN --> RowsErased : erasure worker (M4)
    ACTIVE --> RowsErased : sweep, rows past expiry or data life (M4)
    RowsErased : governed rows deleted, artefact row kept
    note right of ACTIVE
        Excluded from reads by time alone once
        its window ends, before any sweep runs.
        At most one ACTIVE per lineage.
    end note
```

| State | What it means for reads | How it is reached today |
|---|---|---|
| `ACTIVE` ("granted") | Its lineage's rows are visible under its purposes, inside its window and data life | A verified artefact posted to `POST /v1/artefacts`; the seed posts its artefacts the same way, in process |
| `SUPERSEDED` | Replaced by a newer artefact in the same lineage. Its rows stay readable under the *successor's* purposes | A verified artefact whose `supersedes` names an `ACTIVE` artefact of the same Consent Manager |
| `WITHDRAWN` | Nothing in its lineage is readable. Its rows become erasable | A verified `CONSENT_WITHDRAWAL` posted to `POST /v1/artefacts/{id}/withdraw`. The demo's `make demo-withdraw` and withdrawal panel use this route |
| `EXPIRED` | Same effect as an ended window | Never set. Expiry is enforced by condition 3 reading the clock, so an artefact past its window stops authorising reads at the next row evaluation with status still `ACTIVE` (fixture `fixture-expired@testcm`, attack D3); the sweep deletes its rows |
| erased | Not a status: the rows are gone | The erasure worker (withdrawal) or the sweep (expiry, data life) deletes them and records an `ERASED` event with counts and keyed digests only |

### How lineage lets supersession narrow access

Suppose a lineage's first artefact covered `LOAN_ASSESSMENT` and `CROSS_SELL`, and the person later narrows it to `LOAN_ASSESSMENT` only. The supersession is a transaction that:

1. sets the old artefact to `SUPERSEDED`;
2. inserts the new artefact with `supersedes_id` pointing at the old one. The trigger gives it the same `lineage_id`.

No governed row is touched. Rows were matched by lineage, and the lineage's one `ACTIVE` artefact is now the new one, so at commit:

- the rows are still visible under `LOAN_ASSESSMENT`;
- they are invisible under `CROSS_SELL`.

Test D7 (`test_d7_supersession_narrows_purposes_without_retagging`) checks exactly this. It also checks that a sampled row's `xmin`, the id of the transaction that last wrote the row, is unchanged: proof that no row was rewritten. The same mechanism widens access when a successor adds a purpose.

Supersession is restricted to the same Consent Manager: an artefact may only supersede one from the same issuer. The verifier enforces this at step 8 ([section 9](#9-signing)), so one Consent Manager cannot capture another's lineage.

### Withdrawal to exclusion to erasure

```mermaid
sequenceDiagram
    participant CM as Consent Manager
    participant API as Ingestion API, adce_ingest
    participant V as signing.verify
    participant PG as PostgreSQL
    participant W as erasure worker, adce_lifecycle
    CM->>API: POST signed CONSENT_WITHDRAWAL
    API->>V: verify steps 1 to 8b
    V-->>API: verified, issuer matches the target artefact (step 7)
    API->>PG: one transaction: status WITHDRAWN, WITHDRAWN event, erasure task
    PG-->>API: commit; excludedAt read just before it
    API-->>CM: 202 with excludedAt and the erasure task
    Note over PG: Exclusion from here. The next statement evaluates condition 2 and sees WITHDRAWN.
    W->>PG: claim the task, DELETE the lineage's governed rows, children first
    Note over W,PG: The erasable policy admits only rows no purpose can read (attack D9)
    W->>PG: ERASED event with keyed digests, handle pseudonymised, task DONE
```

Built since 2026-11-21: every step above. The erasure worker deletes children before parents and keeps a parent whose children it may not delete (an unclosed foreign-key graph), recording what it kept. The handle becomes `erased:` followed by a keyed digest; the key (the pepper) comes from the environment and is never stored in the database.

**What "erased" means, measured.** Erased means no transaction starting after the deletion can see the rows. An older open transaction still can: a REPEATABLE READ transaction whose snapshot predates the withdrawal keeps reading the rows until it ends, even after the deletion has committed. The preliminary benchmark saw this in all 39 warm runs, and the demo's withdrawal panel shows it live (DECISIONS.md G2-11, amended; attack D2). Dead tuples are not vacuumed by the erasure role, deliberately: VACUUM needs ownership or the MAINTAIN privilege, which the role is kept without, so that time (L3b) is not measured.

First measurements (`bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`, preliminary: one client, idle load, 39 warm runs, medians with min and max): withdrawal commit to the first new query returning zero rows, median 0.0051 s (min 0.0013, max 0.0082); withdrawal commit to the rows deleted and committed with the worker started at once, median 0.0297 s (min 0.0264, max 0.0498). In a deployment the worker's polling interval adds to the second figure.

The run under load (`bench/evidence/2026-11-21_e2-withdrawal-under-load/`) is a different measure, not a repeat of this one: its L1 uses a new connection after the response (this run's poller already holds one) and its erasure worker starts only after the first zero-row read, so its L3a includes L1. Its medians are higher (L1 0.0174 to 0.0234 s, L3a 0.0484 to 0.0669 s) and are not comparable with the figures above. Part of the L3a gap is not explained. A side-by-side table is in that folder's README.

---

## 9. Signing

Signature verification is built, as a library: `src/adce/ingest/signing.py`. Nothing calls it from an HTTP endpoint yet. The specification is `docs/SIGNING.md`, and the decision behind it is D3.

### What is signed

There are two document types, distinguished by a `docType` member inside the signed body: `CONSENT_ARTEFACT` and `CONSENT_WITHDRAWAL`. Their JSON Schemas are in `src/adce/ingest/schemas/`.

The signature covers **the whole document except the `signature` member**, behind a domain-separation prefix:

```
signing input = "adce-v1:" || docType || ":" || JCS(document without "signature")
```

- **JCS** is RFC 8785, the JSON Canonicalization Scheme. It fixes member order, string escaping and number formatting, so one logical document has one byte encoding. ADCE uses the `rfc8785` package, pinned to an exact version because the canonicalisation is part of every stored signature. It is tested against the RFC's own vectors (`tests/unit/test_jcs.py`).
- The rules that JCS does not cover are stricter than JSON:
  - timestamps are `YYYY-MM-DDTHH:MM:SSZ` exactly;
  - an explicit `null` is refused;
  - unknown members are refused;
  - no string may contain a control character (C0, DEL or C1);
  - every string and array is bounded (32 purposes, 16 categories, 683 characters of signature, and so on).

  SIGNING.md describes 683, 32 and 16 as arbitrary choices.
- Algorithms are `RS256` and `ES256`, chosen per Consent Manager from the registry table `consent.consent_manager`, along with a key validity window.

### Verification order

Each step protects the next. Nothing is written anywhere before step 9:

1. Parse the JSON. Duplicate member names, `NaN` and non-JSON constants are refused.
2. Refuse a document that carries `signature.alg`.
3. Validate against the schema for its `docType`.
4. Resolve the Consent Manager. An unknown one is `UNKNOWN_CM`.
5. Read the algorithm and public key from the registry, never from the document.
6. Recompute the signing input and verify. A failure, or a key outside its validity window, is `SIGNATURE_INVALID`.
7. For a withdrawal, check that the target artefact's issuer is this issuer: `WITHDRAWAL_ISSUER_MISMATCH`.
8. For a superseding artefact, check that the superseded artefact's issuer is this issuer: `CROSS_ISSUER_SUPERSESSION`.

   8b. Check every purpose and category is registered: `UNKNOWN_PURPOSE`, `UNKNOWN_CATEGORY`. This comes after the signature, so only an authenticated issuer learns what the organisation registers.
9. Only now store the evidence and project it. *(Built in M2, 2026-11-21.)*

### The three attacks the design closes

Decision D3 records that the earlier format listed its signed fields inside the document (`signedFields`) and carried its algorithm inside the document (`alg`). Three attacks followed from that.

| Attack on the old format | How the current design closes it | Signing vectors that pin it |
|---|---|---|
| **A consent artefact replayed as a withdrawal.** The withdrawal's distinguishing fields were not in the signed list, so a valid artefact signature could be presented as a withdrawal of any artefact | `docType` is inside the signed body, and the signing input carries a `docType` domain prefix, so an artefact's signature is never valid over a withdrawal | V10 (the replay), V17 (signed without the prefix), V18 (an `adce-v2:` prefix) |
| **The document chooses its own verification algorithm** (algorithm confusion) | The algorithm comes from the registry entry for the issuer. A document carrying `signature.alg` is refused at step 2, so a probe is visible rather than ignored | V8 (`alg` present), V24 (a DER-encoded ES256 signature where R‖S is required) |
| **Shortening or reordering the signed-field list** changes what the signature means | There is no list. Every member is signed, and unknown members are refused | V4 (purposes extended after signing), V9 (unknown member added) |

`content_digest`, the replay key, is the sha256 of the signing input. It excludes the signature, so a re-signed identical artefact counts as a duplicate rather than a conflict, since ES256 signatures are randomised.

The committed test vectors (`tests/vectors/signing/vectors.json`) hold 47 cases: V1 to V46, plus V6b. Each has its expected code and the step that must refuse it. They are generated with fresh keys whose private halves are never written down, so a clean clone can check verification without being able to sign. Two of them settle questions the specification first got wrong:

- **V30 proves JCS is really in use.** For ASCII-only documents, sorted compact `json.dumps` produces the same bytes as JCS. V30 includes Devanagari text, which JCS emits raw and `json.dumps` escapes.
- **V44 shows a trailing newline passes every anchored pattern** under Python's `$`. The control-character rule is what refuses it.

The format **has not frozen yet**. SIGNING.md section 6a says it freezes when the first fixture is signed through ingestion (FIXES item 12), which has not happened. After that, any change needs a new prefix, `adce-v2`.

---

## 10. The design decisions

`docs/DECISIONS.md` records **eight** settled decisions, each with the options that were open, the one chosen and the reason. That file holds the full reasoning, including dated amendments. Note that the decision numbers D1 to D8 collide with the attack numbers D1 to D11 in the test plan; this document always says "decision Dn" or "attack Dn".

### Decision D1: who deletes governed rows

- **Open.** `adce_app` held `DELETE` with no policy, so its deletes affected nothing. The owner is filtered too. Nothing could physically erase a withdrawn row.
- **Chosen.** A dedicated non-owner, non-superuser role, `adce_lifecycle`, with its own policies built from the negated read predicate.
- **Rejected.** A `SECURITY DEFINER` function with `BYPASSRLS`, and a superuser worker.
- **Why.** Only this option keeps the erasing identity inside the enforcement model. Then "can it delete live data?" is a testable property (attack D9), not a matter of trust.
- **Amendments.** Three, all dated 2026-11-01:
  - add a `SELECT` policy and column-scoped reads;
  - add the create predicate, condition 7;
  - revoke `INSERT` on `collected_at`.

### Decision D2: the category model

- **Open.** Condition 6 named a table's category, but no mapping existed, so it was never installed.
- **Chosen.** Table-level categories, in `consent.table_category`.
- **Rejected.** A category column on each row, and per-column categories.
- **Why.** The reference scenario needs no finer granularity. Finer models enlarge the planned SMT encoding for expressiveness nothing exercises.
- **Recorded limitation.** Granularity is the whole table.

### Decision D3: the signing specification

- **Open.** The canonicalisation was undefined, and three attacks were possible ([section 9](#9-signing)).
- **Chosen.** JCS over the whole document, with three additions: strict canonical rules, the algorithm taken from the registry, and `docType` plus a domain prefix.
- **Rejected.** Pinning the field list, and JWS with a detached payload.
- **Why.** Signing everything removes a class of bug instead of specifying it carefully.

### Decision D4: supersession

- **Open.** A genuine contradiction. Rows were tied to one artefact that had to be `ACTIVE`, so superseding hid everything under every purpose, while attack D7 expected narrowing.
- **Chosen.** The lineage key.
- **Rejected.** Re-tagging rows at supersession, and a recursive predicate following the chain.
- **Why.** Re-tagging pollutes the withdrawal-latency measurement and destroys the evidence tag. Recursion forces a depth bound into the proof, which would hold only up to that bound.

### Decision D5: what "erased" means

- **Open.** The PRD claimed the retained record "does not identify the principal", while the handle, artefact rows, events and raw evidence all persisted.
- **Chosen.** Delete governed rows, and replace the handle with a peppered HMAC at erasure. The pepper is a secret held outside the database. Literals are stripped from query fingerprints. The evidence is retained, and the retention is stated plainly.
- **Rejected.** Doing nothing beyond row deletion, and crypto-shredding, which is feature F3 and belongs in v2.
- **Also fixes.** The M0 literature log and the rule for acting on its findings.
- **Status.** Built in M4 (2026-11-21): the erasure worker deletes the rows and rewrites the handle with a peppered HMAC; the pepper comes from the environment and is never stored in the database. Amended 2026-11-21 to grant the erasure role exactly `principal_id` and `cm_handle` on `data_principal`. Measured meaning: no transaction starting after the deletion sees the rows; an older open one still can (G2-11).

### Decision D6: the cache comparison arm

- **Open.** The evaluation plan included a TTL cache arm, while the design forbids caching anywhere in the decision path.
- **Chosen.** A standalone trace simulator outside `src/adce/`, with every figure labelled "simulated".
- **Rejected.** Dropping the arm, and a real cache behind a flag.
- **Why.** The comparison is worth keeping, and the invariant is worth more.
- **Status.** Built (S4) as `bench/sim/cache_sim.py`, a worst-case model applied to the read rate E2 measured; its output is labelled SIMULATED. Invariant check 11 enforces that nothing under `src/adce/` imports it.

### Decision D7: which time function

- **Open.** `now()` freezes at the start of the transaction.
- **Chosen.** `clock_timestamp()`.
- **Why.** Expiry is a wall-clock property of the artefact, not of the reader's transaction.
- **Stated plainly.** This does **not** fix attack D2 (snapshot staleness under `REPEATABLE READ`), which is a different problem. Feature F1 would address it.
- **Tested.** Attack D3.

### Decision D8: policies are installed by code, not by migrations

- **Open.** "Derive, do not duplicate" cannot be met in append-only SQL migrations, because every predicate change would add another full copy.
- **Chosen.** Render from `semantics.py` and install with `install.py` after migrations.
- **Rejected.** Duplicating policies per migration, and committing generated migrations.
- **Four conditions:**
  - from M6, refuse unverified policies (met 2026-11-20: the bypass flag is gone);
  - keep `/v1/health` reporting unverified policies (met: it reports verified, unverified and failed counts);
  - a single-source test whose allowlist holds only migration 005;
  - document that installation takes `ACCESS EXCLUSIVE` locks and is not an online operation.
- **Also records** the one sanctioned edit to an applied migration (007). It was edited so that databases holding rows could migrate, and it is tested on a populated database by `test_migration_007_backfill.py`.

---

## 11. Defects found and fixed

Each entry gives the attack, the fix and the test that now catches it. The first four are the ones that were real findings: an attack someone would plausibly mount, discovered by writing an attack or a boundary test, rather than an obvious omission. The rest were gaps in the specification or oversights, found while landing the fixes.

### Real findings

**1. The single-statement purpose toggle (attack A5b).**
- *Attack.* PostgreSQL may evaluate a `WHERE` clause that reads no column of the row *before* each row's policy check. `set_config('app.purpose', ...)` in such a clause can alternate the purpose row by row. One `SELECT`, `UPDATE` or `DELETE` then reached a lineage readable only under `LOAN_ASSESSMENT` and another readable only under `CROSS_SELL`, in a single statement. Equivalent routes:
  - `set_config` in an `UPDATE`'s `SET` expression;
  - a function declared with `SET app.purpose`;
  - `UPDATE pg_settings`, whose rule calls `set_config`.
- *Fix.*
  - The container bootstrap revokes `EXECUTE` on `set_config` from `PUBLIC` and grants it back to `adce_owner` alone, because `pg_dump` output calls it.
  - Migration 011 refuses to run on a database where any runtime role can still call it.
  - Invariant check 13 forbids runtime roles from creating functions, schemas or temporary objects, and forbids any function with `SET app.purpose`.
  - The session helper uses `SET LOCAL`, a statement that cannot run inside another statement.
- *Tests.*
  - `test_a5b_one_statement_cannot_reach_rows_under_two_purposes`;
  - `test_a5b_runtime_roles_cannot_change_a_setting_inside_a_statement`;
  - `test_a5b_second_route_function_with_set_clause_cannot_be_created`;
  - `test_a5b_pg_settings_update_route_is_refused`;
  - `test_a5b_toggle_with_set_config_granted_would_still_check_each_row`, which grants `set_config` back in a rolled-back transaction to show what the revoke prevents;
  - the check 13 tests.
- *Related result.* Attack B10 checked that a `WHERE` clause that *does* read a column is never evaluated on a hidden row (`test_b10_*`). It is not.

**2. The evidence tag and `collected_at`.**
- *Attack.* Once write policies existed, the insert check was the read predicate, keyed on lineage. It did not constrain the evidence tag. `adce_app` could:
  - insert a row naming a superseded artefact of an active lineage as its evidence;
  - `UPDATE` a row's tags to another visible lineage;
  - `UPDATE` `collected_at` forward to revive rows past their data life, with the `WITH CHECK` passing because the row is visible under the new value;
  - insert a row with a future `collected_at` that stays in data life indefinitely, once migration 015 had bounded the range but left the value the application's choice.
- *Fix.*
  - The create predicate, condition 7.
  - Migration 009, which removes `UPDATE` on `artefact_id`, `lineage_id` and `collected_at`.
  - Migration 018, which removes `INSERT` on `collected_at` so the default always applies. Revoking was chosen over a trigger, which would bound the value but still let the application choose it.
- *Tests.*
  - `test_insert_naming_a_superseded_artefact_as_evidence_is_refused`;
  - `test_control_rows_naming_a_superseded_artefact_stay_maintainable`, the positive control;
  - `test_d11a_updating_a_frozen_column_is_refused_by_privilege`;
  - `test_app_cannot_supply_collected_at_at_all`;
  - `test_app_rows_take_collected_at_from_the_default`;
  - invariant check 12.
- *Consequence, recorded in decision D1.* Loading historical data with old collection times would need a role of its own. None exists, and `adce_app` must not become it.

**3. Denial of service by a validly signed document** (SIGNING.md section 6a item 8).
- *Attack.* The predicate does arithmetic per row. Several inputs could break it:
  - **`dataLifeDays` too large.** An artefact with a large enough value makes `collected_at + interval` leave the timestamp range. Every read reaching that lineage then raises an error: one signed document takes out the read path.
  - **Infinite windows.** `'infinity'` as a window end fails *open*: it passes `expiry > start` and never expires.
  - **`collected_at` near the timestamp maximum.** Inserted under a short data life, such a row makes every read of the table fail once a valid supersession lengthens the data life.
- *Fix.*
  - Bounds in the document schema: `dataLifeDays` up to 36500, and four-digit-year timestamps (vectors V33 to V36).
  - The same bounds in the database:
    - migration 014: `data_life_days <= 36500`;
    - migration 015: finite artefact and key windows, and `collected_at` finite and before `10000-01-01`;
    - migration 018 for the application's write path.
  - Each bound is listed as a proof assumption in `semantics.ASSUMPTIONS`. `test_every_proof_assumption_is_enforced_by_the_schema` checks that a schema object backs each one.
- *Tests.* `tests/adversarial/test_predicate_ranges.py`, nine tests. Two of them reproduce the attacks with the bound dropped:
  - `test_without_the_bound_one_row_takes_out_the_read_path`;
  - `test_without_the_bound_an_infinite_row_never_leaves_its_data_life`.

**4. The category condition was never implemented (decision D2).**
- *Defect.* The specification's condition 6 had no table-to-category mapping, so the installed policies left it out entirely. They were more permissive than specified, and no test noticed, because every seeded artefact covered every category.
- *Fix.*
  - Migration 016 adds `consent.table_category`.
  - The installer renders condition 6 with the table's category as a literal, and refuses to install anything if a governed table has no category.
  - Invariant check 8.
  - Fixture F6, which covers every category except `LOAN_DETAILS`.
- *Tests.* `tests/integration/test_category_condition.py`:
  - F6's loan rows are invisible, and cannot be inserted either;
  - its other rows are visible;
  - its loan rows are exactly what `adce_lifecycle` may erase.

  Also `test_8_every_forced_rls_app_table_has_a_category`, and `test_install_refusal.py` for the refusal.
- *Follow-up defect.* Once the condition was real, the seed was found to write rows under artefacts that did not cover them, including parent rows whose children were covered. Fixed by drawing category sets closed over the foreign keys. `test_only_f6s_loan_rows_are_uncovered_in_the_seed` now pins F6 as the only uncovered data.

### Gaps in the specification and oversights

| Defect | Fix | Test |
|---|---|---|
| Supersession hid every row under every purpose: a contradiction in the specification | Lineage key (decision D4, migrations 007 and 008) | `test_d7_supersession_narrows_purposes_without_retagging`, `tests/integration/test_lineage.py` |
| `now()` froze expiry at transaction start | `clock_timestamp()` (decision D7) | `test_d3_expiry_takes_effect_inside_a_long_transaction` |
| `adce_app` held `INSERT`, `UPDATE` and `DELETE` with no policies, so inserts failed and the rest silently affected nothing. Invariant check 2 ("at least one policy") passed anyway | Four write policies per table. Check 2 replaced by "every granted operation has a policy" | `tests/adversarial/test_write_path.py`, `test_2_every_granted_operation_has_a_policy`, `test_2_detects_a_grant_with_no_policy` |
| A `DELETE`-only lifecycle policy targeted nothing: `DELETE ... WHERE lineage_id = <withdrawn>` removed 0 of 51 rows, because `SELECT` policies apply to a `DELETE` that reads a column | `SELECT` policy plus column-scoped read (decision D1 amendment) | `test_d9_lifecycle_erases_every_row_of_a_withdrawn_lineage`, `test_lifecycle_cannot_read_personal_data_columns` |
| `adce_lifecycle` could read `data_principal.cm_handle`, and later `table_category`, neither of which it needs | Migrations 012 and 019 | `test_lifecycle_has_no_access_to_principals`, `test_lifecycle_reads_only_its_predicate_inputs_in_consent` |
| Purpose and category sets were unbounded, and two writers could race past a count cap | Constraint triggers that lock the parent artefact before counting, and code patterns (migration 017) | `tests/adversarial/test_set_caps.py`, including `test_two_writers_racing_for_the_last_slot_cannot_both_win` |
| A private signing key was committed to the repository | Removed, ignored, `make keys` generates random per-deployment keys, old pair rotated (FIXES item 13) | `tests/unit/test_keys.py` |
| Signing vectors did not test what they claimed: V10 alone does not test the domain prefix, and V5 does not prove JCS | V17 and V18 added for the prefix, V30 for JCS | `tests/unit/test_signing_vectors.py` |

---

## 12. Testing

### What the suite contains

`make test` runs three directories against the live Docker stack. On `main` at `ff9e6af`, after `make reset`, `make up`, `make migrate` and `make seed`, it printed `414 passed, 1 warning`. After Phase 2, on 2026-11-20, it printed `473 passed, 1 warning`. After S3, on 2026-11-21, it printed `520 passed, 1 warning` (198 unit, 191 adversarial, 131 integration; `bench/evidence/2026-11-21_ingestion-and-lifecycle/test_summary.txt`). After S4, with invariant check 11, it printed `522 passed, 1 warning`. The warning is a deprecation notice from the `httpx`/Starlette test client.

| Suite | Tests passed (2026-11-20) | What it covers |
|---|---|---|
| `tests/unit/` | 198 | Session-helper validation; the semantics renderer; the installer's refusal without verification; the migration runner; seed determinism and coverage; key generation; JCS against RFC 8785's vectors; the 47 signing vectors |
| `tests/adversarial/` | 191 | Attacks on purpose handling, access paths, roles, lifecycle and write paths; predicate input ranges; set caps; that policy text exists only in `semantics.py` and matches what is installed; invariant checks against the live catalog |
| `tests/integration/` | 131 | Seeded visibility per fixture; lineage triggers; the category condition with F6; the session helper on real and pooled connections; migrations including the 007 backfill on a populated database; dump and restore as owner; health endpoint; installer refusal; verification against the database registry |

These are counts of test cases after parametrisation, from the `-v` output.

### The rules the adversarial suite follows

`docs/evaluation/TESTING.md` section 1 sets the rules:

- **Every test is an attack.** It passes only when the attack fails to obtain data.
- **Every refusal sits next to a positive control.** A control is a case that must succeed: for example, `test_control_insert_under_covering_purpose_succeeds` next to the refused inserts. A test that passes because nothing works proves nothing.
- **Some attacks run as the owner and as the superuser.** The expected outcomes differ, and the difference is documented.

### Attack groups: specified against implemented

The test plan, `docs/evaluation/TESTING.md` plus `docs/evaluation/TESTING_V2.md`, names attacks by group and number. The table below is built from the test function names in `tests/`, not from the plan.

| Group | Specified | Implemented as tests | Not implemented |
|---|---|---|---|
| A: session purpose | A1 to A6, A5b | A1, A2, A3, A5b (six tests), A6. Pooling leak A4 as `test_purpose_does_not_leak_to_next_pooled_request` and `test_a1_purpose_set_in_one_transaction_is_gone_in_the_next` | A5 (purpose changed mid-transaction between statements) |
| B: access paths | B1 to B10 | B10. B5's assertion (no `SECURITY DEFINER` over governed tables) as invariant check 5. Direct reads (B1) are exercised throughout | B2 views, B3 joins, B4 subqueries and CTEs, B6 `COPY`, B7 aggregates, B8, B9 materialised views |
| C: roles | C1 to C6 | All six | none |
| D: lifecycle | D1 to D7, D9 to D11 | D3, D7, D9, D10 (`test_lifecycle_cannot_insert_or_update`), D11a, D11b. D4 via `test_lapsed_artefacts_invisible_under_every_purpose` on the past-data-life fixture | D1, D2, D5, D6 (they need the withdrawal path or erasure, milestone M4) |
| E: audit chain | E1 to E5 | none | All: no chain exists |
| F: ingestion | F1 to F10 | The verifier-level equivalents of F1, F2, F4 to F10 through the signing vectors and `test_signing_registry.py` | Every HTTP-level case, and F3 replay with no duplicate rows: no ingestion endpoint exists |
| G to K: v2 features | F1 to F5 test groups | none | All |

### Invariant checks

These run against the live schema in `tests/adversarial/test_invariants.py`. They catch the most likely real mistake: adding a governed table and forgetting its protection.

| Check | Property | Implemented |
|---|---|---|
| 1 | Every table in `app` has RLS enabled and forced | yes |
| 2 | Every operation granted on a governed table to a non-owner role has a policy (the replaced, stronger form) | yes, with a test showing it fails on a grant without a policy |
| 3 | Every governed table has an indexed `artefact_id` foreign key | yes |
| 4 | Runtime roles own nothing and are not superusers. 4b: the owner is not a superuser | yes |
| 5 | No `SECURITY DEFINER` function reads a governed table | yes |
| 6 | Every policy-referenced column is indexed | yes |
| 7 | `consent_event` is append-only for every role but the owner. 7b: its owner is `adce_owner`. 7c (2026-11-20): `adce_app` cannot insert into it either | yes |
| 8 | Every forced-RLS table in `app` has a category | yes, with a test showing it fails |
| 9, 10 | Constraint sealing (feature F2) | yes, built 2026-11-21 (`make seal-check`) |
| 11 | Nothing in `src/adce/` imports from `bench/` | yes (S4), with a test showing it is not vacuous |
| 12 | `adce_app` cannot update the tags or `collected_at`, or insert `collected_at` | yes |
| 13 | Runtime roles cannot create functions or temporary objects, and no function sets the purpose | yes, with tests showing it fails |

The same file adds checks the numbered list does not have:

- no foreign key from a governed table into `consent` cascades;
- the lifecycle role's column scopes;
- the lifecycle role's `pg_cron` access.

### Signing vectors

There are 47 vectors, described in [section 9](#9-signing). Each is checked twice:

- at the unit level, against an in-memory registry: the expected code and the expected step;
- for 13 of them, against the real `consent.consent_manager` registry in the database (`test_signing_registry.py`).

Every negative vector names a base vector that verifies and differs from it in only the one respect under test, so it cannot pass by failing earlier than intended.

### What a passing suite establishes, and what it does not

**Establishes**, for the code as built:

- the installed policies are exactly the rendering of `semantics.py`;
- every tested access path returns only rows the predicate admits, under every tested purpose and fixture state;
- the tested routes to change the purpose inside a statement are closed;
- the owner is filtered and the superuser is not;
- the erasure role can delete only what no purpose can read, and cannot read personal data;
- the verifier accepts and refuses each of the 47 vectors at the specified step.

**Does not establish:**

- **That the specification itself is right.** Since Phase 2 the installed predicates are proven faithful to `spec.py`, POLICY_COMPILER section 2 written in SMT. If that statement of the semantics is wrong, the proof shows only that the policies are equally wrong.
- **That untested paths do not leak.** Group B is mostly unimplemented, and an adversarial suite is evidence of effort, not proof of absence.
- **Anything about ingestion, erasure, the audit chain or the measurements.** None of them exist.
- **That PostgreSQL's RLS implementation is correct.** That is outside the model.
- **That timing channels are closed.** They are not.
- **That the stated semantics are a correct reading of any law.** The project explicitly does not answer that.

**CI has never been observed to run.** `.github/workflows/ci.yml` runs the same sequence on GitHub Actions. The roadmap's last M1 box, and FIXES item 15, remain open until a run is seen. Until then the suite passing is a local result only.

---

## 13. What is built and what is not

### Milestones

The plan is `docs/history/ROADMAP.md`, revised from M2 onward by `docs/history/ROADMAP_V2.md`. Between M1 and M2 sits a gate of fixes from `docs/history/FIXES.md`, the "decision gate".

```mermaid
flowchart LR
    M0["M0 literature check"] --- M1["M1 foundation"] --- G["Decision gate<br/>FIXES 1-6, 13"] --- M2["M2 ingestion and evidence"]
    M2 --- M3["M3 enforcement completion"] --- M4["M4 lifecycle and erasure"] --- M5["M5 audit chain"]
    M5 --- M6["M6 compiler and Z3 verifier"] --- M6b["M6b features F1-F5"] --- M7["M7 evaluation"] --- M8["M8 write-up"]
    classDef done fill:#d4edda,stroke:#2e7d32,color:#1b5e20
    classDef partial fill:#fff3cd,stroke:#b8860b,color:#5d4300
    classDef todo fill:#f8d7da,stroke:#b71c1c,color:#7f0000
    class M1,G,M2,M4,M6 done
    class M3,M5,M7 partial
    class M0,M6b,M8 todo
```

Green is done, amber is partly done, red is not started. Status as of 2026-11-21.

| Milestone | Status | What exists | What does not |
|---|---|---|---|
| M0 literature check | **Not done; skeleton prepared** | Prior work as summarised in the PRD; `docs/history/M0_GAP_LOG.md` with the D5 decision rule, the two exact claims and six unverified entries | The reading, every verdict, the positioning paragraph: the author's |
| M1 foundation | **Done** | Docker services, migrations, role split, forced RLS, session helper, deterministic seed, invariant checks, CI observed green on every merge | |
| Decision gate | **Done** | FIXES items 1 to 6 and 13; item 7 (audit hash trigger) landed with M2; item 15 (CI observed) | |
| M2 ingestion and evidence | **Done (Phase 3, 2026-11-21)** | `POST /v1/artefacts`, withdrawal route, raw evidence in MongoDB before projection, projection as `adce_ingest`, reconciliation (`python -m adce.ingest.service reconcile`), seed through ingestion (FIXES item 12), signed format frozen | A format adapter for an official standard, which does not exist yet; a compile queue, which the generic policies make unnecessary |
| M3 enforcement completion | **Partly done** | Category condition, write policies, lifecycle policies, A4, A5b, group C, B10, checks 2, 8, 11, 12, 13, index-only artefact lookup | A5, most of group B, a pool reset hook |
| M4 lifecycle | **Done (Phase 3, 2026-11-21)** | Withdrawal in one transaction, Python erasure worker (children first, peppered digests, handle pseudonymised), `consent.lifecycle_sweep()` schedulable on pg_cron as `adce_lifecycle`, attacks D1, D2, D5, D6 | Vacuuming of erased rows by the erasure role, deliberately not granted |
| M5 audit chain | **Done (2026-11-21), with anchors** | Hash trigger from the first event, one-row head, `UNIQUE (prev_hash)`, concurrency tested; `adce.audit.chain` walks the links and recomputes every hash; `POST /v1/audit/verify`, `GET /v1/audit/head`, `make verify`; `adce.audit.anchor`: ES256-signed (position, head hash) anchors in a second, authenticated MongoDB, written by an insert-only user at withdrawals (before the response) and on a timer, verified against every anchor; group E attacks E1 to E10 | The timer is a command (`make anchor-watch`), not a service the stack starts; the anchoring overhead on the withdrawal path is not measured; the limits in section 16, item 11 |
| M6 compiler and verifier | **Done (Phase 2, 2026-11-20)** | Stored-text parser and SMT encoder, independent spec, assumption encoders with enforcement checks, read and create proofs in both directions, counterexamples with reproduction SQL, prove-then-commit installation, health counts, 18 of 18 implemented mutations detected | `/v1/policies` endpoints; mutations M11 to M15, which need features F1, F4, F5 |
| M6b features F1 to F5 | **Four built (F1, F2, F3, F5), one cut (F4)**, 2026-11-21 | Specifications in `docs/history/FEATURES_V2.md`; deviations in DECISIONS D9 to D12; evidence `bench/evidence/2026-11-21_f1-bounded-staleness/`, `_f2/`, `_f3/`, `_f5/` | F4 (cut at gate G2; what it would require is in the README Limitations) |
| M7 evaluation | **Partly done: preliminary** | `bench/` harness; E2 (withdrawal path) and E3 (read overhead, two arms) at one client and idle load (`bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`); E3 at a second data size (`2026-11-21_e3-overhead-large-data/`) and arm 3 without the supporting indexes (`2026-11-21_e4-e5-storage-and-repetitions/`); E1's matrix, 120 of 120 cells (`2026-11-21_e1-attack-matrix/`); E2 under load at three load levels and three withdrawal rates (`2026-11-21_e2-withdrawal-under-load/`, a different harness from the idle run, not comparable with it); E4 at two data sizes and E5 repetitions (`2026-11-21_e4-e5-storage-and-repetitions/`); E5's mutation table | E3 arm 4, E5's complexity sweep |
| M8 write-up | **Not started** | | |

### The five v2 features: F1, F2, F3 and F5 built, F4 cut

`docs/history/FEATURES_V2.md` specifies five features. Each feature that was built was measured against the baseline arm (main without it) in the same harness, because the `v1-baseline` tag cannot run these harnesses (gate G2). None of them exists.

| Feature | What it would do |
|---|---|
| F1 bounded staleness (**built**, 2026-11-21) | Cap how long a stale snapshot may keep reading governed rows, and fence sessions that predate a withdrawal |
| F2 constraint channel sealing (**built**, 2026-11-21) | Find and close the ways unique and foreign-key checks reveal hidden rows, leaving a stated one-bit residual where a constraint must stay global |
| F3 per-lineage crypto-shredding (**built**, 2026-11-21) | Encrypt designated columns per lineage and destroy the key at withdrawal, so backups and replicas become unreadable from then on |
| F4 multi-Consent-Manager reconciliation (**CUT**, 2026-11-21, gate G2; not built) | Define what is visible when several Consent Managers' artefacts cover the same data |
| F5 authorisation time travel (**built**, 2026-11-21) | Let an auditor evaluate the enforcement predicate as of a past instant |

### Where the code and the documents disagree

These are the places, found while writing this document, where a document says something the repository does not do. In each case the code is the authority.

| # | Document and place | Says | Code or catalog shows | Status |
|---|---|---|---|---|
| 1 | `README.md` (since rewritten), "What this repository is right now" | "forced RLS with hand-written reference policies" | Policies are rendered from `semantics.py` and installed by `install.py`. The hand-written ones from migration 005 are dropped at install (decision D8) | Fixed in Phase 1 |
| 2 | `README.md`, reading order | Nine documents | Omits DECISIONS, FIXES, SIGNING and the four `_V2` documents | Fixed in Phase 1 |
| 3 | `README.md`, roles table, and ARCHITECTURE section 6 | Four roles. ARCHITECTURE describes `adce_app` as holding `INSERT` on governed tables | Correct roles, but `adce_app`'s `INSERT` is column-scoped since migration 018 | Fixed in Phase 1 |
| 4 | `docs/history/FIXES.md` item 14 | Purpose is set with `set_config(..., true)` rather than `SET LOCAL`; lists five roles including `adce_fence` and `adce_auditor` | The code uses `SET LOCAL` with `sql.Literal`, and `set_config` is revoked from runtime roles. `adce_fence` and `adce_auditor` do not exist | Fixed in Phase 1 |
| 5 | `docs/design/DATA_MODEL.md` section 7 | "Every governed table carries four policies", followed by a table of six | Six per table, 24 in total | Fixed in Phase 1 |
| 6 | `docs/design/DATA_MODEL.md` section 7, last bullets, and `docs/evaluation/TESTING.md` section 3 check 2 | Check 2 is "at least one policy" | The implemented check 2 is "every granted operation has a policy" (the TESTING_V2 replacement) | Fixed in Phase 1 |
| 7 | `docs/evaluation/TESTING.md` section 3 | Seven invariant checks | Checks 1 to 8, 12 and 13 implemented. 9, 10 and 11 are specified in TESTING_V2 and not implemented | Fixed in Phase 1 |
| 8 | `docs/evaluation/TESTING.md` section 4 | Fixtures are built through the real ingestion path | The seed loads directly as the superuser. Every seeded `source_doc_id` is `seed:<id>` and MongoDB is empty, so CLAUDE.md invariants 5 and 9 do not yet hold for seeded data (FIXES item 12, pending) | Documented in Phase 1; the code change is FIXES item 12, Phase 3 |
| 9 | `docs/design/DATA_MODEL.md` section 1 | `content_digest` is the sha256 of the signing input | Migration 002's comment says "sha256 of canonical raw document". The seed hashes a sorted `json.dumps` of a different, simplified document shape, so seeded digests are neither | Fixed in Phase 1 (seed changed, migration 020) |
| 10 | `docs/history/PRD.md` FR3.3 | Lists the conditions for a visible row without the category condition | Condition 6 is installed on every policy (decision D2) | Fixed in Phase 1 |
| 11 | `docs/history/PRD.md` FR4.5 and section 7 | FR4.5 still says the retained record "does not identify the principal". Section 7 lacks the retained-evidence statement | Decision D5 and FIXES item 10 say FR4.5 was to be reworded and section 7 extended. Neither edit was made | Fixed in Phase 1 |
| 12 | `docs/evaluation/EVALUATION.md` E2 | A cache arm "in the enforcement path" | Decision D6 chose an external simulator. The rewording (FIXES item 9) was not made. Decision D6 also cites "FIXES.md item 11" for it, but the cache item is number 9 | Fixed in Phase 1 |
| 13 | `docs/history/FIXES.md` item 12 and `docs/evaluation/EVALUATION_V2.md` section 5 | 205 principals, 206 artefacts, 9,401 transactions; "evaluated the policy 9,401 times" | `make seed` on `main` gives 206, 207 and 9,396 | Fixed in Phase 1 |
| 14 | `CLAUDE.md`, stack, layout and commands | `z3-solver` in the stack; directories `verifier/`, `lifecycle/`, `audit/`, `bench/`; `make bench` and `make verify` as commands | None of these exists. `make bench` calls `bench.run` and `make verify` calls `adce.verifier.mutate`, neither of which exists, so both targets fail | Fixed in Phase 1 |
| 15 | `docs/design/API.md` | Endpoints for artefacts, policies, audit and lifecycle; an adapter directory `src/adce/ingest/adapters/` | Only `GET /v1/health` exists, and there is no adapters directory | Fixed in Phase 1 (status stated; endpoints themselves are Phase 3) |
| 16 | `docs/design/ARCHITECTURE.md` sections 1, 3.1 and 5 | Diagram shows the verifier, pg_cron jobs and the hash chain. Ingestion "enqueues a compile task". A `MISSING_PURPOSE` metric | None built. No `compile_task` table exists. `cron.job` is empty | Fixed in Phase 1 (status column in ARCHITECTURE section 2) |
| 17 | `docs/design/POLICY_COMPILER.md` sections 3 and 5 | The IR and SMT variables are keyed on `artefact_id`, with no category function | Enforcement is keyed on `lineage_id` and includes the category condition. The IR and SMT sections were not updated for decisions D2 and D4 (and neither is built) | Fixed in Phase 1 |
| 18 | `docs/design/DATA_MODEL.md` section 8 and ARCHITECTURE section 1 | `consent_event` is hash-chained by an insert trigger | No trigger exists. `adce_app` holds `INSERT` on it, so today an application could write audit rows with arbitrary hash values | Fixed in Phase 1 (INSERT revoked by migration 021; trigger is Tier 2) |
| 19 | `docs/history/ROADMAP.md` M3 | All boxes unchecked | Much of M3 landed, recorded in ROADMAP_V2 instead | Fixed in Phase 1 |
| 20 | `src/adce/seed/generate.py` docstring | "Governed tables have forced RLS with SELECT-only policies, so no ordinary role can insert into them" | `adce_app` has insert, update and delete policies since FIXES item 2 | Fixed in Phase 1 |
| 21 | `docker-compose.yml` | Sets `SOLVER_TIMEOUT_SECONDS` for the API | Nothing reads it | Fixed in Phase 2: the verifier reads it as its solver timeout |

---

## 14. The demonstration

The demonstration lives under `demo/` on `main` since 2026-11-21 (sprint step S5). It began on the branch `demo/presentation` for a talk on 2026-11-02 and was merged as its own commit; the branch keeps its history.

**It changes no source.** Nothing under `demo/` edits `src`, `migrations` or `tests`, and `make demo-catalog` shows `git diff --stat` for those directories live. The system being demonstrated is the code the test suite covers.

What it shows:

- a nine-step scripted run (`make demo`). **Step 1 runs `docker compose down -v`, which deletes all three volumes (PostgreSQL, the evidence MongoDB and the anchor MongoDB)**, then rebuilds and reseeds; all data is synthetic, but anything else in those volumes is lost;
- seven **negative controls** (`make demo-controls`). Since the verifier, the three policy controls are refused at install and never reach the tables; the code controls and the lifecycle control show their tests failing, then everything is restored;
- a read-only catalog of the live database, a `psql` prompt as `adce_app`, and six scenarios;
- a local page (`make demo-ui`, http://127.0.0.1:8765) with: the two applications side by side; **a live withdrawal** that leads with the stale-reader finding and shows the old transaction still reading rows after the erasure committed; **signed ingestion** accepted and refused over HTTP; **the verifier** proving the installed policy or a chosen mutation, with its counterexample; **the measured results**, read from the benchmark's `summary.json`; the query bar, attack console and scripted steps;
- one real HTTP smoke test against the running API container (`make smoke-http`);
- an optional large seed (`make seed-large`): the default seed unchanged plus 5,000 synthetic principals and 274,017 transactions, through signed ingestion, with a Scale panel on the page and a withdrawal of a principal with thousands of rows (`bench/evidence/2026-11-21_large-seed/`).

How to run it, and everything about it, is in `demo/README.md`.

---

## 15. Running it from a clean clone

You need Docker with Compose, GNU make, Python 3.11 or later, and network access for the first image build. All commands run from the repository root. These are the steps in `README.md`:

```sh
cp .env.example .env
python -m venv .venv && . .venv/bin/activate   # Windows Git Bash: . .venv/Scripts/activate
make install     # pip install -e ".[dev]"
make keys        # random Consent Manager key pairs into seed/keys/ (git-ignored)
make up          # docker compose up -d --build --wait
make migrate     # 32 migrations as adce_owner, then the policy installer, the anchor store, fence role and key store provisioning
make seed        # synthetic data, seed 20261005, loaded as the superuser
make test        # unit, adversarial and integration suites
```

What you should see:

- `make migrate` prints one `applied NNN_...sql` line per migration on an empty database, then an `installed policies on app.<table>` line for each of the four tables and `verified 28 policies FAITHFUL with z3 5.3.3`. If any policy did not prove faithful it would print `install refused:` with the clause and verdict, and leave the policies already in force.
- `make seed` prints a JSON summary whose row counts match [section 5](#5-the-data-model) and whose fingerprint is `23e5968bb2e04e3238f210b78d3bffd1e0a58aec9e399a50338b58f9bbfa1c83`.
- `make test` ends with `522 passed`.
- `curl localhost:8000/v1/health` returns `"status":"ok"` with `"verifiedPolicies":24,"unverifiedPolicies":0,"failedVerifications":0`.

**Wall-clock durations observed while writing this.** These were taken on 2026-11-01 on one Windows 11 machine with Docker Desktop and all images already built, so they are not clean-clone or cold-cache figures. They are for orientation only, not performance measurements; the project's rule is that measurements come from `make bench`.

| Command | Time |
|---|---|
| `make reset` | 2.5 s |
| `make up` | 9.9 s |
| `make migrate` | 1.0 s |
| `make seed` | 0.9 s |
| `make test` | 18 s (pytest reported 17.64 s) |

A first `make up` on a new machine also builds two images, which was not timed here.

**Things that will trip you up:**

- **The PostgreSQL bootstrap runs only on an empty data volume.** It creates `adce_owner`, installs pg_cron and pgcrypto, and revokes `set_config`. After changing it, or after pulling a commit that changed it, run `make reset` (which deletes both volumes; all data is synthetic), then `make up`, `make migrate` and `make seed`. Migrations 010 and 011 refuse to run on a stale volume, with messages that say exactly this.
- **`make keys` refuses to overwrite existing keys.** Without keys, `make seed` stops and points at `make keys`.
- **A checkout from commits `d414ec9` to `afb2bf7`** that ran `make migrate` will see `applied migration 007_lineage_key.sql has been edited`. Run `make reset` (decision D8).
- **`make bench` reloads the seed when it finishes**, because the harness ingests and erases its own lineages. It stops if free disk falls under 10 GB.
- **`make worker` without a task filter erases the seed's withdrawn fixtures.** That is what it is for; run `make seed` afterwards to get them back.
- **`make demo` step 1 deletes the database volumes** (see [section 14](#14-the-demonstration)). `make demo-ui` and `python -u demo/demo.py --from 2` do not.

---

## 16. Limitations

These are the limits of the system as built. A few are of the design itself.

**1. A superuser bypasses everything.** PostgreSQL superusers ignore row-level security, forced or not (attack C2, `test_c2_superuser_is_not_filtered_documented_limitation`). ADCE is a control against application error and ordinary access, not against a compromised administrator. The design keeps every ADCE role a non-superuser, and the table owner is filtered (attack C1), but the bootstrap `postgres` role exists and is unfiltered.

**2. Backups, replicas and the write-ahead log are not erased.** The design deletes governed rows. Deleted rows remain in the write-ahead log, in any base backup and on any replica. PRD section 7 puts erasure from backups out of scope and says so. Feature F3 (crypto-shredding, built 2026-11-21, item 8d) narrows this for one designated column: a PostgreSQL backup holds ciphertext and no key once the key store, outside PostgreSQL, has destroyed it; a copy of the key store defeats it, and every other column is erased by `DELETE` only. Erasure of the live rows is built (the erasure worker and the sweep).

**3. Snapshot staleness under `REPEATABLE READ` is bounded only by a session-declared bound, and by a worker that must be running.** A transaction whose snapshot was taken before a withdrawal committed keeps seeing the artefact as `ACTIVE`, and keeps reading the rows, for as long as it stays open. The policy's own lookup of `consent_artefact` is served from that same old snapshot, so it cannot notice. The choice of `clock_timestamp()` (decision D7) does not help, because this is MVCC visibility, not clock choice.

Under `READ COMMITTED`, each statement takes a fresh snapshot and sees the withdrawal. Both are now tested (attack D2) and measured in the preliminary benchmark: a REPEATABLE READ transaction opened before the withdrawal kept reading the rows for its whole 2-second hold in 39 of 39 warm runs, and kept reading them after the erasure had deleted and committed them. So **erased means no transaction starting after the deletion can see the rows; an older open transaction still can** (DECISIONS.md G2-11, amended). Feature F1 (built, 2026-11-21) bounds that window in two ways. Mechanism 1 is a conjunct in every `adce_app` policy: a session whose transaction is older than its bound reads no governed rows. The bound is the session's `app.max_stale_seconds`, 5 seconds if unset or empty, zero or negative admits nothing, and a value that is not a small integer raises; the verifier proves the conjunct faithful (mutation M11 is detected). Mechanism 2 is the fence worker: a role outside the data path (`adce_fence`, no access to any governed or consent table) that ends `adce_app` sessions whose `backend_xmin` is at least as old as a withdrawal's transaction, and writes a `FENCED` event for each. What it does not do: a session can raise its own bound, so mechanism 1 alone does not bound a hostile one; the worker bounds sessions only while it is running (`make fence-watch`; nothing in the stack starts it) and its default action, cancel, does nothing to a session idle in a transaction, the commonest stale reader (terminate does); it ends sessions that are stale only because an older transaction holds the oldest snapshot back (false positives, measured); and a long analytic transaction, READ COMMITTED included, stops returning governed rows once it is older than its bound. Measured, preliminary (`bench/evidence/2026-11-21_f1-bounded-staleness/`): with the baseline predicate a stale reader still read the rows 3.495 s after the withdrawal, the whole of its 3.5 s hold; with a declared bound of 1 s the last read with rows was 0.941 s after the commit, and with 2 s, 1.932 s. The conjunct costs 1 to 3 ms (7 to 16 %) on the default seed's aggregate and about 9 % (8 to 10 %) on the large seed's; the large seed's join was 13 to 14 % faster with it, which is not explained; see EVALUATION.

**4. Granularity is the table, not the column.** Each governed table has one data category (decision D2). An artefact covering some but not all attributes of a category, for example a phone number but not a name, is approximated by the whole table. Per-column categories were considered and named as the natural extension. They would need column privileges alongside RLS, and a proof covering both.

**5. Constraint checks reveal hidden rows.** PostgreSQL's referential and uniqueness checks bypass row security. A session that can see nothing can still learn whether a hidden row exists:

- by attempting an insert that would violate a unique key or primary key;
- by referencing a row through a foreign key.

The composite `(artefact_id, lineage_id)` key can reveal whether a given artefact exists. Today these channels are **open**: nothing seals them, and POLICY_COMPILER section 9 lists them as out of scope.

Feature F2 (built 2026-11-21, item 8b) closed the channels this schema had that could be closed. What stays is a **one-bit channel**: deleting a parent says whether it has children the session cannot read. It is stated as a residual leak and asserted by a test; no rate limit is built.

**6. Timing channels are out of scope.** The time a query or an error takes may reveal that hidden rows exist. The project does not attempt constant-time behaviour and says so.

**7. The literature check has not been done.** The positioning against prior work in [section 3](#3-prior-work) is the project's own summary, not yet verified by the planned M0 search.

**8. The proof covers the predicate against the stated semantics, and nothing else.** Since Phase 2 every installed policy is proven faithful to `spec.py` before it is committed. The proof does not cover:

- whether `spec.py` is the right reading of what an artefact authorises;
- the modelling choices of POLICY_COMPILER section 9 (integer seconds, one instant per evaluation, the supported SQL subset);

- PostgreSQL's implementation of RLS;
- side channels, except the constraint channels F2 closed (and the one bit it states);
- key state (F3): that nothing decrypts after a key is destroyed is shown by test, not by the proof;
- trigger correctness (F5): that the history equals the state held at each instant is shown by test (F5.7), not by the proof.

**8b. Constraint channels: closed where they could be, one bit stated (F2, built 2026-11-21).** PostgreSQL does not apply row security to unique and referential-integrity checks, so a session that may write a row of its own could ask whether a row it may not read exists. The analyser found three channels in this schema: the primary keys (a session could supply an id with `OVERRIDING SYSTEM VALUE`; `ON CONFLICT DO NOTHING` answered with no error), the foreign keys between governed tables (a reference to a hidden parent succeeded, one to no parent failed), and the delete direction. Migration 028, generated by the planner, takes the id columns out of the application role's reach and puts an RLS-aware check beside each foreign key that refuses a hidden parent with the native key's own error. Measured, preliminary (`bench/evidence/2026-11-21_f2-constraint-sealing/`): an attacker's accuracy at telling a hidden row from nothing fell from 1.00 to 0.50 for each of the four closed probes, and stayed at 1.00 for the delete direction, which is not closed. The write path costs 1.38 times for a 1,000-row batch and 1.09 times for a single insert. What it does not do: deleting a parent still says whether it has children the session may not read (one bit per attempt: referential integrity has to be global, and no rate limit is built); no global unique constraint exists in this schema, so the class 3 constraint trigger that FEATURES_V2 designs for one is not built; the normalised error is a layer in the supported access path (`adce.db.errors`, the API handler), because PostgreSQL's native errors cannot be rewritten and still reach a client that sends SQL on its own connection; timing is out of scope; a session row security does not apply to (the superuser) is not asked by the reference check. The proof does not cover side channels; F2 does not touch it.

**8c. Authorisation time travel, built, with a limit on what it can log (F5, built 2026-11-21).** A compliance officer can ask whether a past access was authorised without reconstructing the answer by hand. Three history tables, kept by triggers, record artefact state with system time (`sys_from`, `sys_to`); the artefact's own consent window is application time, so the history is bitemporal. A read-only role, `adce_auditor`, has a read policy that is the enforcement predicate evaluated over the history at an instant it declares in `app.as_of` (integer epoch seconds); the verifier proves that policy faithful to its own specification, and `adce_app`'s policies have no as-of branch, so the setting is inert for it (mutation M15, giving `adce_app` the auditor's policy, is detected as OVER_PERMISSIVE). `POST /v1/audit/replay` asks the policy and also names the artefact version in force then. Measured, preliminary (`bench/evidence/2026-11-21_f5-time-travel/`): history writes cost a few tens of microseconds per artefact (6 history rows per ingested artefact of the benchmark's shape, 1 per withdrawal), the auditor's reads cost 1.04 to 1.24 times the application's, and `adce_app`'s policy text is byte-identical to before. What it does not do: the history starts at migration 030 (an artefact that had already left ACTIVE has no earlier version, so an earlier instant is refused); `sys_from` is the trigger's clock just before commit, so an instant within that sliver of a change can show the new state early, and instants are whole epoch seconds; rows that have been erased cannot be judged; setting `app.as_of` as `adce_app` is not logged (PostgreSQL has no hook on SET), it is inert, and only a replay request made as another role is recorded; a recorded query shape is not what is replayed, because nothing writes `consent.processing_log`; the proof covers the auditor's predicate against its specification, not the history, which the triggers' tests cover.

**8d. Crypto-shredding reaches backups only for the key, and the key store has backups of its own (F3, built 2026-11-21).** `DELETE` leaves data in the write-ahead log, base backups and replicas. F3 encrypts a designated column (`app.customer.national_id_enc`, AES-256-GCM) under a per-lineage key held in a key store outside PostgreSQL, so a PostgreSQL backup or WAL segment holds ciphertext and metadata and nothing that decrypts; a withdrawal marks the key destroyed in its own transaction and the key is then deleted from the store. The specification kept the wrapped key in PostgreSQL, where a backup taken before the withdrawal would still contain it, so the key store was moved out (decision D12, gate G2). This is the technique of Scope et al. (DEXA 2021), integrated with consent state and measured, not a new one. Measured, preliminary (`bench/evidence/2026-11-21_f3-crypto-shredding/`): reading the encrypted column costs about 88 times the plain read per row with the key cached and thousands of times with a key-store round trip per row, dominated by round trips (the destroyed-flag check per decrypt), not by AES. What it does not do: a copy of the key store taken before a withdrawal still decrypts (the guarantee is about destruction onward, not retroactive); the deployment key (KEK) is in the application process, and a KMS or HSM, the production answer, is not built; losing the KEK makes every designated column unreadable; decryption is in the application, not in a SQL function, so the database cannot be asked to decrypt; the designated column cannot be filtered or indexed; only a withdrawal destroys a key (expiry and the data-life sweep delete rows, not keys); and the seed does not populate the column.

**8e. A backward step of the database clock can refuse a withdrawal (F5, known, not fixed).** The history triggers of migration 030 take `sys_from` and `sys_to` from `clock_timestamp()`, and a check constraint requires `sys_to >= sys_from`. If the wall clock steps back between two changes of the same artefact, by more than the time between them, the second change would end a version before it began. PostgreSQL refuses it (`consent_artefact_history_check`) and the whole transaction rolls back.

- **When.** Only when an artefact changes again very soon after its last change, for example a withdrawal straight after ingestion, as the tests and the smoke test do. The purpose and category history tables have the same rule. Seen with Docker Desktop on Windows, whose virtual machine's clock is adjusted while it runs.
- **What a client sees.** `409 CONSTRAINT_REFUSED` on the withdrawal. **The consent is still ACTIVE and the data still readable**: no event is written and no erasure is queued. The refusal must not be treated as a withdrawal.
- **Workaround.** Send the withdrawal again after a moment; the same signed document is accepted. An immediate retry can be refused again until the clock has passed the earlier time. Checked by moving a version's `sys_from` 3 seconds ahead: refused, refused again at once, then accepted (202) after 3.5 seconds, with one event, one erasure task and a valid audit chain.
- **How often (2026-12-29, one Windows machine with Docker Desktop).** One backward step, of 103 ms, in 40 seconds of continuous clock readings in one session. An error in two of three local runs of `make test` (892 to 895 tests), none in the CI run on Linux. These are counts from single runs, not a rate to rely on.
- **Not new.** Two affected tests repeated on `main` at `4fe3479`, before the one-command start was merged, gave 2 errors in 2,000 test runs.

A fix would need a new migration, for example one that never lets `sys_to` fall before `sys_from`. None is built.

**9. The purpose is trusted.** The threat model is a forgetful or buggy application, not one that deliberately declares a false purpose. A session that declares `LOAN_ASSESSMENT` gets `LOAN_ASSESSMENT` rows, whatever it does with them.

A related edge case: a role may preset a purpose for its own future sessions with `ALTER ROLE <itself> SET app.purpose = ...`. The session helper's `SET LOCAL` overrides it, but it means "no purpose declared" and "no purpose in force" are not always the same (POLICY_COMPILER section 9).

**10. Consent metadata is not governed.** The consent tables have no RLS, and `adce_app` can read all of them, including every principal's handle.

**11. The audit chain's limits, and what anchoring does and does not close.** A trigger computes every event's hash from the previous one, overriding any hash an inserter supplies, and `UNIQUE (prev_hash)` refuses a fork. `adce.audit.chain` (behind `POST /v1/audit/verify` and `make verify`) recomputes every hash and finds an edited entry exactly (TESTING.md E1, E2). By itself it does not detect an owner who recomputes the chain from an edit onward, or deletes the last entries (E3, E4); both pass chain verification, by test. Anchors close both up to the last anchor (E7, E8, by test): `adce.audit.anchor` records the chain's (position, head hash), signed with ES256 by a key held outside PostgreSQL, in a separate MongoDB with authentication on, where the application's user can only insert (E6). Every anchor is checked at verification, a forged or edited one is rejected and counted (E10), and an anchor of a chain that does not verify is refused. It is written after the withdrawal commits and before the response; if the store is unreachable the withdrawal stands, the response says so and the timer takes the head up. What it leaves open: entries added after the last anchor are covered by the chain alone (E9, by test), so the gap is whatever accrued since the last anchor, and is bounded by the timer interval only while the timer runs (`make anchor-watch`, default 60 s, a chosen setting and not a measurement; nothing in the stack starts it); an attacker who controls the database, the anchor store (its admin credential, which the seed uses to reset it, included) and the signing key can rewrite the chain and forge anchors; and on this one-machine setup the database, the store and the key share a host. The E2 evidence predates anchoring, and anchoring adds work before a withdrawal responds; that cost is not measured.

**12. Read overhead grows with the rows a query reads.** The policy is checked once per row read, and each check is an index lookup of the row's lineage in the consent tables. In the preliminary benchmark (`bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`, N = 50 per cell, one client, idle load), a one-row lookup cost 1.00x the unenforced query, one account's transactions 1.69x, a three-table join 4.22x, and an aggregate over all 9,443 transactions **13.70x**, with 9,443 consent lookups. On the large seed (`bench/evidence/2026-11-21_e3-overhead-large-data/20261121T060943Z/summary.md`, 274,017 transactions, same harness and N), the join cost **20.03x** and the full aggregate **43.36x**, with 274,017 lookups: the overhead of whole-table reads grows with the data. A one-row lookup stayed near parity (1.12x). Without the supporting indexes (arm 3, default seed) the join and the full aggregate take 11.64x and 13.09x as long again. Sizes beyond these two are not measured.

**13. Policy installation is not an online operation.** It takes `ACCESS EXCLUSIVE` locks on every governed table. It is meant for deployment time only.

**14. Unregistered purposes or categories refuse the whole artefact.** Step 8b refuses an artefact naming a purpose or category the organisation has not registered. Reference data must therefore be provisioned before artefacts arrive.

**15. Timestamps must be second-precision.** The reference format requires it, and a Consent Manager's milliseconds cannot be normalised after signing. An official format would need its own adapter with its own canonicalisation.

**16. Scale and setting.** Everything runs on a single node with synthetic data at a modest scale. The API has no authentication. Authenticity comes from document signatures, not the transport. Every measurement so far is preliminary: one machine and one run per setting. E3 and E4 were measured by one client at idle load; E2 was measured at idle load and, in a separate run, with up to 8 concurrent reader clients.

**17. Dead tuples are not vacuumed by the erasure role, deliberately.** VACUUM needs ownership or the MAINTAIN privilege; the erasure role is kept without either, so that it cannot alter or maintain the governed tables. Erased rows therefore remain as dead tuples until autovacuum or an owner's VACUUM removes them, and VACUUM cannot remove tuples an older open snapshot can still see. That time (L3b) is not measured.

**18. The cache comparison is simulated.** EVALUATION.md's comparison with a caching enforcement approach is a model applied to the measured read rate, not a measured system, and is labelled SIMULATED wherever it appears (decision D6).

**19. Scaling.** The policy runs one consent lookup for every row a query reads, so the cost of a query that reads many rows grows with the rows read: 13.70x on the small seed and 43.36x on the large seed for an aggregate over every transaction (item 12). One way to reduce it was tried, S1, and did not help: replacing `clock_timestamp()` with a per-statement time left the plan, with its per-row lookup, unchanged on both seeds, and the verifier rejects the changed policies against the current specification (`bench/evidence/2026-11-21_s1-statement-clock/`; D7 unchanged). Other ways are future work; none is built or measured.

---

## 17. Glossary

The first eleven entries are reused from the demonstration guide (`demo/README.md`), adapted where this document's terms are more exact. The remainder are added for this document.

| Term | Meaning |
|---|---|
| **Principal** (data principal) | The person the data is about. Each has a handle such as `fixture-active@testcm` |
| **Consent artefact** (artefact) | One signed consent record: which purposes, which categories of data, from when until when, and how long data may be kept |
| **Consent Manager** | The outside service that holds a person's consents and sends signed artefacts and withdrawals. Here it is simulated, with two test Consent Managers (one RS256, one ES256) |
| **Purpose** | A registered reason for using data, such as `LOAN_ASSESSMENT` or `CROSS_SELL`. A transaction declares one, and rows are visible only if the artefact covers it |
| **Data category** | The kind of data a table holds, for example `LOAN_DETAILS` for loan applications. An artefact lists the categories it covers |
| **Data life** | How many days after collection a row may still be used, set by the artefact. Older rows are hidden even while consent is in force |
| **Lineage** | A chain of artefacts for one principal, where each new artefact replaces (supersedes) the previous one. Rows are tagged with their lineage, so a replacement takes effect without rewriting them |
| **Governed table** | A table of personal data whose rows are filtered by consent: `app.customer`, `app.account`, `app.txn` (transactions) and `app.loan_application` |
| **`adce_app`** | The database role applications connect as. Not the tables' owner and not a superuser |
| **Lifecycle role** (`adce_lifecycle`) | The role that erases data no purpose may see any longer, such as after a withdrawal |
| **Seed, fixture principals** | The seed is the synthetic data, generated identically from a recorded number. Fixture principals are six at fixed handles, each in one interesting state |
| **Data fiduciary** | The organisation that holds and uses the data. One, "Example Lending Ltd", in the seed |
| **Table owner** (`adce_owner`) | Owns the schemas and runs migrations. Filtered by forced RLS like any other role |
| **Superuser** (`postgres`) | PostgreSQL's administrator role. Not filtered by RLS: a stated limitation |
| **Row-level security (RLS)** | A PostgreSQL feature that adds a policy's boolean condition to every query on a table. *Forced* RLS applies it to the table's owner too |
| **Policy** | One RLS rule on one table, for one command and one role. `USING` filters existing rows; `WITH CHECK` tests new or changed rows |
| **Session purpose** | The setting `app.purpose`, declared with `SET LOCAL` once per transaction |
| **`SET LOCAL`** | Sets a configuration value for the current transaction only. It is cleared at commit or rollback |
| **`set_config`** | The PostgreSQL function that changes a setting from inside a statement. Revoked from runtime roles (attack A5b) |
| **Fail closed** | When in doubt, return nothing. A missing or unknown purpose yields zero rows, not every row |
| **The six conditions** | Lineage match, status `ACTIVE`, inside the window, purpose covered, within data life, category covered ([section 6](#6-how-enforcement-works)) |
| **Evidence tag, enforcement tag** | A governed row's `artefact_id` (which artefact authorised collection; never changes) and `lineage_id` (what the policy matches) |
| **Read predicate, create predicate, erasable** | `authorises_read` is conditions 1 to 6. `authorises_create` adds condition 7, for inserts only. `erasable` means no purpose can read the row, used by the lifecycle role |
| **Supersede** | Replace an artefact with a newer one in the same lineage, narrowing or widening what it covers |
| **Withdrawal** | The principal revoking an artefact. It sets status `WITHDRAWN` and makes the lineage's rows erasable |
| **Erasure** | Physical deletion of governed rows. Not a status flag (CLAUDE.md invariant 8). Built: the erasure worker and the sweep |
| **MVCC, snapshot** | Multi-version concurrency control: each transaction reads from a snapshot of committed data. Under `REPEATABLE READ` the snapshot is fixed at the first statement |
| **JCS** | RFC 8785, the JSON Canonicalization Scheme: one byte encoding per JSON document |
| **Signing input** | `"adce-v1:" + docType + ":" + JCS(document without signature)`, the bytes the signature covers |
| **Domain separation** | Putting the document type into the signed bytes, so a signature for one type of document is never valid for another |
| **Signing vectors** (V1 to V46, V6b) | Committed sample documents, each with the outcome and step at which verification must produce it |
| **SMT, Z3** | Satisfiability modulo theories: deciding whether a logical formula can be true. Z3 is a solver for it. Planned for the verifier, not used yet |
| **Faithfulness** | The property, not yet proven, that the installed policy admits exactly the rows the artefact semantics permit. Two forms: read and create |
| **Proof assumption** | A property every database state satisfies, enforced by a named constraint or index, that the planned proof may rely on (`semantics.ASSUMPTIONS`) |
| **Negative control** | A test run with one protection deliberately removed, to show the test then fails, so it is known to test that protection |
| **Positive control** | A case next to a refusal that must succeed, so the refusal is not passing because nothing works |
| **Constraint channel** | Learning that a hidden row exists through a unique or foreign-key check, which PostgreSQL applies regardless of RLS |
| **DPDP** | India's Digital Personal Data Protection Act, 2023, the motivating setting in PRD section 1 |
| **PRD, FR, NFR** | `docs/history/PRD.md`, the product requirements document. FR numbers are functional requirements, NFR non-functional |
| **SQLSTATE 42501** | PostgreSQL's error code for insufficient privilege, raised for a refused write |
| **v1, v2** | v1 is the baseline system with the decision-gate fixes. v2 is v1 plus the five features. Only part of v1 exists |

**Overloaded identifiers.** The design documents reuse letters across different numbering schemes. Read each by its context:

| Prefix | Meanings |
|---|---|
| D | Decisions D1 to D8 (DECISIONS.md); attacks D1 to D11 (group D, lifecycle) |
| M | Milestones M0 to M8 (ROADMAP); compiler mutations M1 to M17 (POLICY_COMPILER section 7, TESTING_V2) |
| F | Features F1 to F5 (FEATURES_V2); attacks F1 to F10 (group F, ingestion); fixture states F6 to F8 (TESTING_V2). F6 the fixture is `fixture-no-loan-details@testcm` |
| A | Attacks A1 to A6 and A5b (group A, purpose); artefact mutations A1 to A6 (POLICY_COMPILER, TESTING_V2) |
| E | Experiments E1 to E9 (EVALUATION, EVALUATION_V2); attacks E1 to E5 (group E, audit) |
| V | Signing vectors V1 to V46 and V6b |
| R | Multi-Consent-Manager combining rules R1 to R6 (feature F4) |
