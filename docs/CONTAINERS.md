# Running the local container demonstration

This stack is for a local demonstration with synthetic data. It includes PostgreSQL, two MongoDB stores, the API, an initialization job and the demo page. Published ports bind to the local machine. See [SECURITY_DEMO.md](SECURITY_DEMO.md) before allowing anyone else to reach the page.

## First start

Install Docker Desktop (or Docker Engine with Compose), start it, and run these commands from the repository root:

```sh
docker compose -f docker/setup.yml run --rm make-env
docker compose up -d
docker compose ps -a
```

The setup image generates a `.env` containing random deployment secrets and the `COMPOSE_FILE` setting that enables `docker-compose.demo.yml`. It refuses to overwrite an existing `.env`; preserve that file and the volumes together. The first command may build and download images. On first start, `init` creates signing keys, applies migrations, installs and verifies policies, provisions stores and seeds the default data. It should exit successfully; the API and page should become healthy. The first database initialization may take several minutes. If startup reports a failed dependency, inspect `docker compose ps -a` and `docker compose logs init` and retry `docker compose up -d` after checking the cause.

Open <http://127.0.0.1:8765/>. The API is at `127.0.0.1:8000`; the databases are also published on loopback only. Do not run two stacks with these same host ports. The demonstration image has no Docker socket or `make`; the page hides operations that require them.

## Daily use

```sh
docker compose up -d
docker compose ps -a
docker compose logs --tail 50 init
docker compose stop
```

`stop` preserves containers, volumes, keys and data. A later `up -d` runs initialization again; it should report existing keys, no pending migrations and that the database was not seeded. `docker compose down` removes containers and network but keeps named volumes. Neither command should be followed by `-v` unless you intend to erase that project's data and keys.

For an HTTP check against this container stack:

```sh
docker compose exec -T demo-ui python demo/smoke_http.py
```

The smoke test creates and withdraws synthetic records and writes audit entries; it is not read-only.

## Reset

The page's **Reset demo data** control reloads the synthetic seed. It changes data. For a completely new deployment, first back up the `.env` and the database and key volumes if anything must be retained. Then deliberately remove only that Compose project's volumes and its `.env`, rerun first start, and understand that old signatures and encrypted data cannot be recovered with newly generated keys. Verify the project name and volume list before any destructive command; never reuse another project's volume names.

## Moving to another machine or VPS

For a fresh deployment, transfer the source and build images on the destination, generate a new `.env` there, and follow first start. Keep the page on loopback unless a separately assessed access arrangement is needed. For a migration that must preserve existing data, securely back up and restore **all** matching database volumes, signing-key volumes and the original `.env` together; test recovery before retiring the original. Do not commit or share secrets, private keys or backups. A VPS is not automatically safe for public access; the current demo has known state-changing GET routes and no authentication or CSRF protection. See [CADDY.md](CADDY.md) and [SECURITY_DEMO.md](SECURITY_DEMO.md).
