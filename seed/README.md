# Seed

`seed/keys/` holds the simulated Consent Managers' key pairs. It is not in the repository: run `make keys` once per clone, before `make seed`. The keys are synthetic, generated at random for this deployment, protect nothing, and must never be used for anything other than local tests. `make keys` refuses to overwrite existing keys; to rotate, delete them and run it again, knowing that every signature made with the old keys stops verifying.

The keys are random rather than derived from the recorded seed, so the seed determines the fixture data and the keys are per deployment. The committed signing vectors in `tests/vectors/signing/` carry their own public keys and are what pin signature behaviour across machines (docs/SIGNING.md section 5).

Commits before the key rotation of 2026-11-01 contain a private key at `seed/keys/test_cm_private.pem`. It is in the history permanently and is no longer registered anywhere: nothing it signs verifies against a seeded database.
