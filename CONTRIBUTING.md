# Contributing

Bug reports and pull requests are welcome. For a larger change, please open an issue first so the approach can be agreed.

## Setup

Follow [docs/guides/DEVELOPMENT.md](docs/guides/DEVELOPMENT.md), then check that `make test` passes. Read [docs/design/ARCHITECTURE.md](docs/design/ARCHITECTURE.md) before changing code, and [docs/design/DATA_MODEL.md](docs/design/DATA_MODEL.md) before changing the schema.

## Rules that must hold

- Enforcement belongs in the database. Do not add consent checks to application code or cache policy decisions.
- Fail closed: a missing or unknown purpose returns no rows.
- Every governed table has forced row-level security, and applications connect as `adce_app`.
- Verify signatures before storing or acting on an artefact.
- Audit entries are append only, and raw evidence is never modified.

[CLAUDE.md](CLAUDE.md) has the full working agreement, for people and coding agents alike.

## Pull requests

- Add tests with the change. A new table, view or function needs an adversarial test.
- Never edit an existing migration; add the next numbered file. Index every column a policy reads.
- Run `make test`, `make verify` and `ruff check src tests`.
- Quote performance numbers only from recorded benchmark runs.
- Update the documentation when behaviour changes.
