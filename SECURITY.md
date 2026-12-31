# Security policy

ADCE is a research prototype. Only the latest release receives fixes.

## Reporting a vulnerability

Please do not open a public issue. Use **Report a vulnerability** under this repository's **Security** tab, and include the steps to reproduce and the impact.

Bypasses of consent enforcement, signature verification, the policy verifier or the audit chain are especially useful to hear about.

## Known limits

These are documented and do not need a report:

- [Limitations](docs/LIMITATIONS.md): superuser access, a falsely declared purpose, residual side channels.
- [Demo page](docs/guides/SECURITY_DEMO.md): it has no authentication and must stay on the local machine.

The passwords in `.env.example` and `docker-compose.yml` are development defaults for ports bound to `127.0.0.1`.
