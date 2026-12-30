# Documentation

## Start here

| Document | What it covers |
|---|---|
| [OVERVIEW.md](OVERVIEW.md) | The whole system in one place, with a glossary |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Components, request flows and failure modes |
| [CODE_TOUR.md](CODE_TOUR.md) | Where each behaviour lives in the code |
| [STATUS.md](STATUS.md) | What is built, measured and cut, with evidence |
| [LIMITATIONS.md](LIMITATIONS.md) | What the system does not do |

## Running it

| Document | What it covers |
|---|---|
| [CONTAINERS.md](CONTAINERS.md) | The one-command container demo |
| [DEVELOPMENT.md](DEVELOPMENT.md) | Host setup, database roles, pgAdmin and offline builds |
| [../demo/README.md](../demo/README.md) | A guide to the demo page and scripts |
| [SECURITY_DEMO.md](SECURITY_DEMO.md) | Known weaknesses of the demo page |
| [CADDY.md](CADDY.md) | Optional access through a reverse proxy (untested) |

## Reference

| Document | What it covers |
|---|---|
| [DATA_MODEL.md](DATA_MODEL.md) | PostgreSQL schema, MongoDB collections and indexes |
| [POLICY_COMPILER.md](POLICY_COMPILER.md) | How consent becomes policy, and what the proof covers |
| [SIGNING.md](SIGNING.md) | Signed document format, canonicalisation and verification order |
| [API.md](API.md) | REST endpoints and error codes |

### Diagrams

[Consent schema](images/er_core.svg) · [Governed data](images/er_app.svg) · [PostgreSQL and MongoDB links](images/integration.svg)

## Testing and evaluation

| Document | What it covers |
|---|---|
| [TESTING.md](TESTING.md), [TESTING_V2.md](TESTING_V2.md) | Adversarial suite and schema invariants |
| [EVALUATION.md](EVALUATION.md), [EVALUATION_V2.md](EVALUATION_V2.md) | Experiments and how results are reported |
| [evidence/](evidence/) | Recorded runs behind every published number ([commit ids](evidence/COMMITS.md)) |

## Design history

These record how the project developed. Dates and statuses are as of the time of writing; [STATUS.md](STATUS.md) is current.

| Document | What it covers |
|---|---|
| [PRD.md](PRD.md) | Requirements, scope and prior work |
| [DECISIONS.md](DECISIONS.md) | Design decisions and rejected alternatives |
| [FEATURES_V2.md](FEATURES_V2.md) | Specification of the v2 features |
| [FIXES.md](FIXES.md) | Corrections made to the first version |
| [ROADMAP.md](ROADMAP.md), [ROADMAP_V2.md](ROADMAP_V2.md) | Milestones |
| [M0_GAP_LOG.md](M0_GAP_LOG.md) | Template for the literature check, not yet completed |
