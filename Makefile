.PHONY: install keys up down reset migrate seed test unit adversarial integration bench verify fmt worker sweep sweep-schedule sweep-unschedule

# Optional local overrides; see .env.example.
-include .env

POSTGRES_PASSWORD ?= devsuper
OWNER_PASSWORD ?= devpassword
APP_PASSWORD ?= devapp
LIFECYCLE_PASSWORD ?= devlifecycle
INGEST_PASSWORD ?= devingest
SEED ?= 20261005
PG_OWNER_DSN ?= postgresql://adce_owner:$(OWNER_PASSWORD)@localhost:5432/adce
PG_APP_DSN ?= postgresql://adce_app:$(APP_PASSWORD)@localhost:5432/adce
PG_LIFECYCLE_DSN ?= postgresql://adce_lifecycle:$(LIFECYCLE_PASSWORD)@localhost:5432/adce
PG_INGEST_DSN ?= postgresql://adce_ingest:$(INGEST_PASSWORD)@localhost:5432/adce
PG_SUPERUSER_DSN ?= postgresql://postgres:$(POSTGRES_PASSWORD)@localhost:5432/adce
MONGO_URI ?= mongodb://localhost:27017/adce_evidence

export POSTGRES_PASSWORD OWNER_PASSWORD APP_PASSWORD LIFECYCLE_PASSWORD INGEST_PASSWORD SEED
export PG_OWNER_DSN PG_APP_DSN PG_LIFECYCLE_DSN PG_INGEST_DSN PG_SUPERUSER_DSN MONGO_URI

install:
	python -m pip install -e ".[dev]"

# Random per-deployment Consent Manager keys into seed/keys/ (git-ignored).
# Refuses to overwrite: delete the files to rotate (docs/SIGNING.md section 5).
keys:
	python -m adce.seed.keys

up:
	docker compose up -d --build --wait

down:
	docker compose down

# Drops both database volumes. The postgres bootstrap only runs on an empty volume.
reset:
	docker compose down -v

# Installs the policies and proves them faithful before committing (M6).
migrate:
	python -m adce.db.migrate --dsn "$(PG_OWNER_DSN)" --dir migrations
	python -m adce.compiler.install --dsn "$(PG_OWNER_DSN)"

seed:
	python -m adce.seed.generate --seed $(SEED)

# The erasure worker needs ERASURE_PEPPER in the environment (DECISIONS.md D5).
worker:
	python -m adce.lifecycle.worker

sweep:
	python -m adce.lifecycle.sweep

sweep-schedule:
	python -m adce.lifecycle.sweep --schedule

sweep-unschedule:
	python -m adce.lifecycle.sweep --unschedule

test:
	pytest tests/unit tests/adversarial tests/integration -v

unit:
	pytest tests/unit -v

adversarial:
	pytest tests/adversarial -v

integration:
	pytest tests/integration -v

# Writes bench/results/<timestamp>/ and reloads the seed when it finishes.
bench:
	python -m bench.run --config bench/config.json

# Proves the installed policies faithful, then runs the mutation tests and
# writes their table to docs/evidence/. The audit chain check arrives with M5.
verify:
	python -m adce.verifier.verify
	python -m adce.verifier.mutate --report

fmt:
	ruff check --fix src tests bench && ruff format src tests bench
