# PRD: Artefact-Driven Consent Enforcement (ADCE)

## 1. Problem

Under India's Digital Personal Data Protection Act, 2023, consent to process personal data must be purpose-specific and withdrawable, and the Rules introduce registered Consent Managers through which a person gives, reviews and withdraws consent across organisations from one interface. The Consent Manager rule takes effect on 13 November 2026.

Inside an organisation, that consent is typically checked in application code, separately in every service, report, dashboard and script that reads the database. Three consequences follow:

1. Any access path that omits the check reads data it should not.
2. A withdrawal is only effective once every such path has been found and changed.
3. There is no reliable way to demonstrate afterwards that no query used the data for an unconsented purpose.

## 2. Prior work this builds on

State this accurately. Do not claim the field is empty.

- **Konstantinidis, Holt, Chapman, PVLDB 15(2), 2021, Enabling Personal Consent in Databases.** Formalises consent constraints, computes consent-abiding answers by query rewriting, implemented on PostgreSQL, evaluated on TPC-H and ICU data. This is the closest existing work.
- **Compliance in Databases: A Study of Structural Policies and Query Optimization, arXiv 2604.15861, 2026.** Policy grammar for content-based compliance policies and analysis of their interaction with query planning, covering PostgreSQL row-level security.
- **Sieve, arXiv 2511.14629, 2025.** Scalable fine-grained access control enforcement with query rewriting, caching, and policy selection by query context including purpose.
- **Agrawal et al., VLDB 2002, Hippocratic Databases**, and **Byun and Li, VLDB Journal 17(4), 2008, Purpose Based Access Control.** The lineage of purpose as a database concept.
- **Shastri et al., PVLDB 13(7), 2020, GDPRbench.** Cost of retrofitting databases for data protection obligations.

**What none of them do:** generate enforcement policies from signed consent artefacts, machine-check that a generated policy faithfully represents its artefact, or measure the withdrawal path rather than the read path.

## 3. What ADCE is

A PostgreSQL-based system that:

1. Receives signed consent artefacts, verifies them, and retains the originals as evidence.
2. Compiles each artefact into row-level security policies, and proves the generated policies admit exactly the rows the artefact authorises, both for reading and for creating rows.
3. Enforces those policies on every query, with no cooperation required from application code.
4. Propagates withdrawal transactionally into query exclusion, then into physical erasure.
5. Records every consent event in a tamper-evident log.
6. Measures the lifecycle: withdrawal to exclusion, withdrawal to erasure, and the query overhead of enforcement.

## 4. Users and roles

| Role | Interacts how | Expectation |
|---|---|---|
| Data principal | Indirectly, through a Consent Manager | Withdrawal takes effect everywhere, promptly and verifiably |
| Application service | Opens a session, declares a purpose, runs ordinary SQL | No consent logic in its own code |
| Compliance officer | Reads audit log, runs verification | Can demonstrate what happened and that the record is unaltered |
| Database administrator | Operates the system | Enforcement is not bypassable by ordinary table ownership |
| Consent Manager (simulated) | Posts artefacts to the ingestion API | Signed documents are accepted or rejected deterministically |

## 5. Functional requirements

### FR1 Artefact ingestion
- FR1.1 Accept artefacts as signed JSON over HTTP.
- FR1.2 Verify the signature against the registered Consent Manager key. Reject with a specific error on failure.
- FR1.3 Store the raw document unmodified in MongoDB before any projection.
- FR1.4 Project verified fields into PostgreSQL in one transaction with the purposes and categories it covers.
- FR1.5 Record a `GRANTED` event in the audit log as part of the same transaction.
- FR1.6 Reject replays: an artefact id already present is idempotent, not an error, unless its content differs.
- FR1.7 Support amendment and supersession: a new artefact may supersede an earlier one by id reference.

### FR2 Policy compilation and verification
- FR2.1 Generate RLS policy predicates from artefact content, not from hand-written rules.
- FR2.2 Prove with an SMT solver that the generated predicate admits exactly the rows the artefact permits.
- FR2.3 On proof failure, produce the counterexample row and refuse to install the policy.
- FR2.4 Recompile and re-verify when an artefact is amended, superseded, withdrawn or expired.
- FR2.5 Record every compilation and verification outcome.

### FR3 Enforcement
- FR3.1 Every governed table has forced row-level security.
- FR3.2 A session declares its purpose per transaction.
- FR3.3 A query returns a row only if an artefact covers it, is `ACTIVE`, is within its validity window, covers the declared purpose, covers the data category of the row's table, and the row is within its permitted data life. (The category condition was added by DECISIONS.md D2; the six conditions are written once in `src/adce/compiler/semantics.py`.)
- FR3.4 An unset, empty or unknown purpose yields zero rows.
- FR3.5 Enforcement applies through views, functions, joins and subqueries, not only direct table access.

### FR4 Lifecycle
- FR4.1 A withdrawal artefact sets status to `WITHDRAWN`, writes an audit event, and queues an erasure task, atomically.
- FR4.2 Exclusion from query results is effective at commit, with no cache invalidation step.
- FR4.3 A scheduled job performs physical erasure of governed rows for withdrawn and expired artefacts.
- FR4.4 Data life expiry is detected and processed without an external request.
- FR4.5 Erasure deletes the principal's governed rows and replaces `data_principal.cm_handle` with a peppered HMAC. The record retained afterwards contains no plaintext identifier, and no linkage to the principal that is reversible without the deployment pepper: erasure records identify what was erased by a peppered digest over identifiers only, never over row contents. Consent evidence (the artefact row, its audit events and the raw signed document) is retained; see section 7. (Reworded 2026-11-20 per DECISIONS.md D5 and FIXES.md item 10. The earlier wording, "does not identify the principal", was not true of the design, since the evidence still names the principal.)
- FR4.6 Erasure is recorded as an `ERASED` event.

### FR5 Audit
- FR5.1 Events are append only.
- FR5.2 Each event stores the hash of the previous event and its own hash over canonical content.
- FR5.3 Concurrent inserts are serialised so the chain cannot fork.
- FR5.4 A verification routine walks the chain and reports the first mismatching entry.
- FR5.5 The latest hash is exportable for external anchoring, because a hash chain does not detect truncation of the tail. *(Built 2026-11-21 as signed anchors in a separate, authenticated MongoDB: `adce.audit.anchor`.)*

### FR6 Evaluation harness
- FR6.1 Generate workloads mixing queries with consent lifecycle events at configurable rates.
- FR6.2 Measure withdrawal-to-exclusion and withdrawal-to-erasure latency under load.
- FR6.3 Measure query overhead against an unenforced baseline, per query type, with execution plans.
- FR6.4 Measure storage overhead of tags and consent tables.

## 6. Non-functional requirements

- NFR1 Single-node deployment, reproducible via Docker Compose.
- NFR2 Deterministic: seeded data generation, recorded versions, repeatable runs.
- NFR3 All measurements produced by the harness, never hand-written.
- NFR4 The artefact format sits behind an adapter interface so the official Consent Manager format can replace the reference format by changing one module.

## 7. Out of scope

- Building a Consent Manager platform or any end-user interface for giving consent.
- Distributed or multi-region deployment.
- Real personal data of any kind. Synthetic only.
- Legal determination of compliance.
- Erasure from backups and replicas. State this limitation explicitly in the report rather than implying coverage. *(Narrowed 2026-11-21 by F3: for the one designated column, a backup of PostgreSQL holds ciphertext and no key once the key store, which is outside PostgreSQL, has destroyed the key; a copy of the key store defeats it. Every other column is still erased by DELETE only.)*
- Erasure of consent evidence. After erasure the consent artefact row, its audit events and the raw signed document in MongoDB are retained, and the raw document names the principal. This is deliberate (DECISIONS.md D5): erasing personal data and keeping a record of what was consented to pull in opposite directions, and the consent artefact is that record. The project states the tension rather than claiming to resolve it, and makes no legal determination about it.

## 8. Success criteria

| # | Criterion |
|---|---|
| S1 | The adversarial suite in `docs/evaluation/TESTING.md` passes, including owner-bypass and pooled-connection leakage cases |
| S2 | Policy verification catches every injected artefact or policy mutation in the mutation test set |
| S3 | Withdrawal-to-exclusion and withdrawal-to-erasure latencies are measured and reported under at least three load levels |
| S4 | Query overhead is reported per query type with plans explaining the cost |
| S5 | Audit chain verification detects every injected tamper, and the truncation limitation is demonstrated rather than hidden |
| S6 | The system runs end to end from `docker compose up` on a clean machine |

## 9. Reference scenario used throughout

A lending application. A data principal consents through a Consent Manager to the purpose `LOAN_ASSESSMENT` over the category `BANK_TRANSACTIONS`, valid one year, data life one year. The loan service reads the data under that purpose. A marketing dashboard attempts the same read under `CROSS_SELL` and receives nothing. The principal later withdraws, after which both receive nothing and the data is erased on the next scheduled run.
