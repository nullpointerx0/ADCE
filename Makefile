.PHONY: pgadmin pgadmin-down pgadmin-reset wheelhouse api-image-offline anchor-keys anchor anchor-reset anchor-watch fence fence-watch seal-check shred-reconcile install keys up down reset migrate seed test unit adversarial integration bench verify fmt worker sweep sweep-schedule sweep-unschedule demo demo-record demo-controls demo-catalog demo-psql demo-ui demo-withdraw demo-scenarios smoke-http seed-large test-large e1

# Optional local overrides; see .env.example.
-include .env

POSTGRES_PASSWORD ?= devsuper
OWNER_PASSWORD ?= devpassword
APP_PASSWORD ?= devapp
LIFECYCLE_PASSWORD ?= devlifecycle
INGEST_PASSWORD ?= devingest
SEED ?= 20261005
ANCHOR_INTERVAL_SECONDS ?= 60
SCALE ?= demo
# Host ports of the compose services (.env.example). The host workflow connects on the same ports compose publishes.
ADCE_POSTGRES_PORT ?= 5432
ADCE_MONGO_PORT ?= 27017
ADCE_ANCHOR_PORT ?= 27018
ADCE_API_PORT ?= 8000
ADCE_PGADMIN_PORT ?= 5050
PG_PORT ?= $(ADCE_POSTGRES_PORT)
ANCHOR_PORT ?= $(ADCE_ANCHOR_PORT)
ADCE_API_URL ?= http://127.0.0.1:$(ADCE_API_PORT)
PG_OWNER_DSN ?= postgresql://adce_owner:$(OWNER_PASSWORD)@localhost:$(ADCE_POSTGRES_PORT)/adce
PG_APP_DSN ?= postgresql://adce_app:$(APP_PASSWORD)@localhost:$(ADCE_POSTGRES_PORT)/adce
PG_LIFECYCLE_DSN ?= postgresql://adce_lifecycle:$(LIFECYCLE_PASSWORD)@localhost:$(ADCE_POSTGRES_PORT)/adce
PG_INGEST_DSN ?= postgresql://adce_ingest:$(INGEST_PASSWORD)@localhost:$(ADCE_POSTGRES_PORT)/adce
PG_SUPERUSER_DSN ?= postgresql://postgres:$(POSTGRES_PASSWORD)@localhost:$(ADCE_POSTGRES_PORT)/adce
MONGO_URI ?= mongodb://localhost:$(ADCE_MONGO_PORT)/adce_evidence

export POSTGRES_PASSWORD OWNER_PASSWORD APP_PASSWORD LIFECYCLE_PASSWORD INGEST_PASSWORD SEED
export PG_OWNER_DSN PG_APP_DSN PG_LIFECYCLE_DSN PG_INGEST_DSN PG_SUPERUSER_DSN MONGO_URI
export ADCE_POSTGRES_PORT ADCE_MONGO_PORT ADCE_ANCHOR_PORT ADCE_API_PORT ADCE_PGADMIN_PORT PG_PORT ANCHOR_PORT ADCE_API_URL

install:
	python -m pip install -e ".[dev]"

# Random per-deployment Consent Manager keys into seed/keys/ (git-ignored).
# Refuses to overwrite: delete the files to rotate (docs/SIGNING.md section 5).
keys:
	python -m adce.seed.keys
	python -m adce.audit.anchor keygen

# The audit anchor signing key, kept apart from the Consent Manager keys: seed/anchor_keys/
# (git-ignored). Refuses to overwrite. A clone that already has Consent Manager keys runs this alone.
anchor-keys:
	python -m adce.audit.anchor keygen

# seed/anchor_keys is created first so Docker does not create it (as root, on Linux) when it
# mounts it into the api container; the anchor signing key is written there by `make keys`.
up:
	mkdir -p seed/anchor_keys
	docker compose up -d --build --wait

# The API image without network access from inside the build: wheels for the image's
# Linux platform are downloaded on the host into wheelhouse/ (git-ignored), then the
# image is built from them with --no-index. Same result as `make up`'s plain build.
# Use when pip inside `docker compose build api` cannot reach PyPI.
wheelhouse:
	python -c "import tomllib, pathlib; p = tomllib.load(open('pyproject.toml', 'rb')); pathlib.Path('wheelhouse').mkdir(exist_ok=True); pathlib.Path('wheelhouse/requirements.txt').write_text('\n'.join(p['build-system']['requires'] + p['project']['dependencies']) + '\n')"
	python -m pip download --disable-pip-version-check --only-binary=:all: 	  $(foreach v,17 24 27 28 31 34 35 36,--platform manylinux_2_$(v)_x86_64) --platform manylinux2014_x86_64 --platform any 	  --python-version 3.12 --implementation cp --abi cp312 --abi abi3 --abi none -d wheelhouse -r wheelhouse/requirements.txt
	python -m pip download --disable-pip-version-check --only-binary=:all: --platform manylinux2014_x86_64 --platform any --python-version 3.12 --implementation cp --abi cp312 --abi abi3 --abi none -d wheelhouse -r docker/demo-requirements.txt

api-image-offline:
	docker compose -f docker-compose.yml -f docker/compose.wheelhouse.yml build api

down:
	python docker/stack_down.py

# Drops the volumes (PostgreSQL, the evidence MongoDB, the anchor MongoDB, and pgAdmin's settings if they exist). The postgres bootstrap only runs on an empty volume.
reset:
	python docker/stack_down.py -v

# pgAdmin, to browse the database (opt-in, compose profile "tools"; never started by up, demo or demo-ui).
# http://127.0.0.1:5050 (ADCE_PGADMIN_PORT), loopback only. The login is PGADMIN_DEFAULT_EMAIL and PGADMIN_DEFAULT_PASSWORD from the
# environment or the untracked .env (see .env.example); there is no default password.
pgadmin:
	@if [ -z "$(PGADMIN_DEFAULT_EMAIL)" ] || [ -z "$(PGADMIN_DEFAULT_PASSWORD)" ] || [ "$(PGADMIN_DEFAULT_PASSWORD)" = "change-me-before-use" ]; then \
	  echo "Set PGADMIN_DEFAULT_EMAIL and your own PGADMIN_DEFAULT_PASSWORD in .env or the environment (see .env.example); refusing to start pgAdmin without them." >&2; exit 1; fi
	docker compose --profile tools up -d --wait pgadmin
	python docker/pgadmin/wait_ready.py
	@echo "pgAdmin is up at http://127.0.0.1:$(ADCE_PGADMIN_PORT) (loopback only). Stop it with: make pgadmin-down"

# Stops and removes the pgAdmin container. Its settings volume stays, so the saved login and preferences survive.
pgadmin-down:
	docker compose --profile tools stop pgadmin
	docker compose --profile tools rm -f pgadmin

# Stops pgAdmin and deletes its settings volume (its saved login, any saved passwords, preferences). Nothing else.
# The volume is named <compose project>_pgadmindata; the project is the folder name unless COMPOSE_PROJECT_NAME is set.
PGADMIN_VOLUME = $(or $(COMPOSE_PROJECT_NAME),$(shell basename "$(CURDIR)" | tr 'A-Z' 'a-z'))_pgadmindata
pgadmin-reset: pgadmin-down
	docker volume rm $(PGADMIN_VOLUME)

# Installs the policies and proves them faithful before committing (M6).
migrate:
	python -m adce.db.migrate --dsn "$(PG_OWNER_DSN)" --dir migrations
	python -m adce.compiler.install --dsn "$(PG_OWNER_DSN)"
	python -m adce.audit.anchor provision
	python -m adce.lifecycle.fence_worker provision
	python -m adce.crypto.shred provision

seed:
	python -m adce.seed.generate --seed $(SEED)

# The large demonstration seed: the default seed unchanged plus SCALE=demo
# (about 5,000 principals) or SCALE=stress (about 50,000). make seed restores
# the default. Evidence: bench/evidence/*_large-seed/.
seed-large:
	python -m adce.seed.large --scale $(SCALE)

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

# Checks on the loaded large seed (make seed-large first). Not part of make
# test or CI, which load only the default seed.
test-large:
	pytest tests/large -v

# E1: the attack catalogue by role by state, generated from the test run's own
# junit report (bench/e1_report.py). Copy the output to bench/evidence/ to quote it.
E1_OUT ?= bench/results/e1
e1:
	pytest tests/adversarial/test_e1_matrix.py -q -p no:cacheprovider -o junit_family=legacy --junitxml=$(E1_OUT)/junit.xml
	python -m bench.e1_report $(E1_OUT)/junit.xml $(E1_OUT)

# Writes bench/results/<timestamp>/ and reloads the seed when it finishes.
bench:
	python -m bench.run --config bench/config.json

# Proves the installed policies faithful, runs the mutation tests (their table goes to
# bench/evidence/), and verifies the audit chain (M5); fails if any of the three fails.
verify:
	python -m adce.verifier.verify
	python -m adce.verifier.mutate --report
	python -m adce.audit.chain verify
	python -m adce.audit.anchor verify
	python -m adce.seal.analyser check

# Invariant check 9 (F2): no open constraint channel; every unique key lineage-prefixed or registered.
# Exits 1 on a problem. `python -m adce.seal.analyser` prints every constraint on a governed table, classified.
seal-check:
	python -m adce.seal.analyser check

# F3: delete the key of every lineage PostgreSQL says was destroyed (the retry for a key store that was down at withdrawal).
# `python -m adce.crypto.shred keygen` prints a new ADCE_KEK.
shred-reconcile:
	python -m adce.crypto.shred reconcile

# Anchor the audit chain's head: once, or on a timer (whenever the head has moved).
anchor:
	python -m adce.audit.anchor once

# The fence worker (F1): act on sessions whose snapshot predates a withdrawal. Once, or on a timer
# (nothing in the stack starts it). FENCE_ACTION is cancel (default) or terminate.
fence:
	python -m adce.lifecycle.fence_worker once

fence-watch:
	python -m adce.lifecycle.fence_worker loop

anchor-reset:
	python -m adce.audit.anchor reset

anchor-watch:
	python -m adce.audit.anchor loop --interval $(ANCHOR_INTERVAL_SECONDS)

fmt:
	ruff check --fix src tests bench && ruff format src tests bench

# --- Demonstration (code under demo/ only; never edits src, migrations or tests) ---
# Recordings land in demo/recordings/. Images must already be built:
# the demo starts the stack with --no-build, so it needs no network.
DEMO_LOG ?= demo/recordings/run.txt

demo:
	python -u demo/demo.py

demo-record:
	python -u demo/demo.py 2>&1 | tee $(DEMO_LOG)

demo-controls:
	python -u demo/negative_controls.py

demo-catalog:
	python -u demo/catalog.py

demo-psql:
	bash demo/psql_as_app.sh

# PRD section 9's two applications side by side, http://127.0.0.1:8765
demo-ui:
	python demo/ui/server.py

# Withdraws fixture-active@testcm's consent through the signed HTTP route;
# undo with `make seed`.
demo-withdraw:
	python demo/ui/withdraw.py

# Six scenarios, each denial beside its positive control (additive; make demo
# is unchanged). Needs the database make demo leaves.
demo-scenarios:
	python -u demo/scenarios.py

# One real HTTP smoke test against the running API container (demo/smoke_http.py).
smoke-http:
	python -u demo/smoke_http.py
