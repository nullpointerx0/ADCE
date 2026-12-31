# Documentation

## Start here

| Document | What it covers |
|---|---|
| [OVERVIEW.md](OVERVIEW.md) | The whole system in one place, with a glossary |
| [STATUS.md](STATUS.md) | What is built, measured and cut, with evidence |
| [LIMITATIONS.md](LIMITATIONS.md) | What the system does not do |
| [DECISIONS.md](DECISIONS.md) | Design decisions and rejected alternatives |

## Design

| Document | What it covers |
|---|---|
| [design/ARCHITECTURE.md](design/ARCHITECTURE.md) | Components, request flows and failure modes |
| [design/CODE_TOUR.md](design/CODE_TOUR.md) | Where each behaviour lives in the code |
| [design/DATA_MODEL.md](design/DATA_MODEL.md) | PostgreSQL schema, MongoDB collections and indexes |
| [design/POLICY_COMPILER.md](design/POLICY_COMPILER.md) | How consent becomes policy, and what the proof covers |
| [design/API.md](design/API.md) | REST endpoints and error codes |
| [SIGNING.md](SIGNING.md) | Signed document format, canonicalisation and verification order |

Diagrams: [consent schema](images/er_core.svg) · [governed data](images/er_app.svg) · [PostgreSQL and MongoDB links](images/integration.svg)

## Guides

| Document | What it covers |
|---|---|
| [guides/CONTAINERS.md](guides/CONTAINERS.md) | The one-command container demo |
| [guides/DEVELOPMENT.md](guides/DEVELOPMENT.md) | Host setup, database roles, pgAdmin and offline builds |
| [../demo/README.md](../demo/README.md) | A guide to the demo page and scripts |
| [guides/SECURITY_DEMO.md](guides/SECURITY_DEMO.md) | Known weaknesses of the demo page |
| [guides/CADDY.md](guides/CADDY.md) | Optional access through a reverse proxy (untested) |

## Testing and evaluation

| Document | What it covers |
|---|---|
| [evaluation/TESTING.md](evaluation/TESTING.md), [TESTING_V2.md](evaluation/TESTING_V2.md) | Adversarial suite and schema invariants |
| [evaluation/EVALUATION.md](evaluation/EVALUATION.md), [EVALUATION_V2.md](evaluation/EVALUATION_V2.md) | Experiments and how results are reported |
| [../bench/evidence/](../bench/evidence/README.md) | Recorded runs behind every published number |

## History

These record how the project developed. Dates and statuses are as of the time of writing; [STATUS.md](STATUS.md) is current.

| Document | What it covers |
|---|---|
| [history/PRD.md](history/PRD.md) | Requirements, scope and prior work |
| [history/FEATURES_V2.md](history/FEATURES_V2.md) | Specification of the v2 features |
| [history/FIXES.md](history/FIXES.md) | Corrections made to the first version |
| [history/ROADMAP.md](history/ROADMAP.md), [ROADMAP_V2.md](history/ROADMAP_V2.md) | Milestones |
| [history/M0_GAP_LOG.md](history/M0_GAP_LOG.md) | Template for the literature check, not yet completed |
