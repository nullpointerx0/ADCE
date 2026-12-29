# Security of the demonstration page

Status, 2026-11-22: Part B (the threat model, public and presenter modes, hardening, tests) has not started. It begins after 2026-12-04, on its own branch, and
ends at gate G-SEC with the user's confirmation. Until then the page is for local use only: it binds to 127.0.0.1 and must not be exposed. This file records
what is known now; Part B replaces it with the threat model.

## Known weaknesses of the current page (v2.0-ui)

**It changes data over GET.** These routes of `demo/ui/server.py` commit changes to the database, the anchor store or the key store, and all of them answer GET:

| Route | What it changes |
|---|---|
| `/api/live/withdraw` (and `?source=large`) | ingests an artefact, withdraws it, erases its rows; with `source=large`, withdraws and erases an existing large-seed person |
| `/api/live/stale` | the same kind of withdrawal, with two open readers and the fence worker |
| `/api/live/shred` | ingests, encrypts, withdraws, destroys a key |
| `/api/live/asof` | ingests and withdraws |
| `/api/live/ingest` | ingests a signed artefact (the accepted and replay cases) |
| `/api/live/audit` | writes a signed anchor (the tampering itself rolls back) |
| `/api/run/<step or scenario>` | runs a demonstration script; most write data |

`/api/live/seal` creates and removes its own rows. The two routes that take POST are `/api/sql` (a statement applied for real) and `/api/reset` (reloads the seed).

**Why that matters.** The Host check refuses a request whose `Host` is not this server's own address, which stops DNS rebinding, and the Origin check refuses a POST
from another site. A cross-site GET is not stopped by either: an image tag or a link on any web page open in the same browser sends a legitimate `Host` and no
`Origin`, so it can trigger any route in the table on a page that is running locally. There is no authentication, no session and no CSRF token. For a page on
127.0.0.1 used by its owner this is a known limitation; for any exposure beyond that it is not acceptable.

**Published ports and the development passwords.** Every port the compose file publishes (PostgreSQL 5432, the two MongoDB instances 27017 and 27018, the API 8000) binds
`127.0.0.1` only, so nothing outside this machine can reach them; the containers still reach each other on the compose network. Before 2026-11-22 they bound all
interfaces, and were reachable from the LAN with the development passwords. The development passwords remain (for example the bootstrap superuser's default in
`docker-compose.yml`): they are acceptable only because the ports are loopback-only. Checked on 2026-11-22: the four ports were closed on all four non-loopback
addresses of the development machine and open on 127.0.0.1. Any later change that publishes a port on another address must replace these defaults first.

**pgAdmin holds the database superuser password.** Added with the one-command start: the pgAdmin container writes a password file from `POSTGRES_PASSWORD` (mode 0600) into its settings volume, so its two ADCE server entries connect without asking. The pgAdmin login is then the only thing between a browser on this machine and a superuser session, and that login can also download the file. In the development setup the pgAdmin login is whatever you put in `.env`. pgAdmin binds `127.0.0.1` only; do not publish it through a tunnel or a proxy. The port settings (`ADCE_*_PORT`) change the port number only, never the address.

## Required of Part B (not done now)

- Every endpoint that changes data (withdraw, stale readers, shredding, the past judged, ingestion, scripted steps, audit tamper, Apply for real, Reset)
  uses POST, with the Origin check and a CSRF token. GET never changes data.
- Tests, one per route in the table above: a GET changes nothing (rows, anchors, keys and the audit log are the same before and after) and returns 405.
- The tests and the controls above are in addition to the rest of Part B (public viewer and presenter modes, the restricted SQL box, headers, network layout).

## Decisions on record

- The Origin check stays as it is. The user's own temporary ngrok tunnel (basic auth, `--host-header=rewrite`) to show the page to one teammate is not part of
  Part B: through it the page and its GET routes work, and the SQL box and Reset fail with 403. That is accepted; no exception is added.
- When Part B starts, ask the user whether ngrok or Caddy is the proxy.
