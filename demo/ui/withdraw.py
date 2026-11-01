"""Withdraw fixture-active@testcm's consent, standing in for the Consent Manager.

    python demo/ui/withdraw.py

Ingestion arrives with M2, so there is no service yet that receives a signed
CONSENT_WITHDRAWAL; this sets the artefact's status as the projection will,
as the superuser, in a terminal and not in the page, so the page never holds
a connection that can write consent state. Nothing is restarted or
invalidated afterwards: the next query is evaluated against the new state.

Undo with `make seed`.
"""

import psycopg

from adce.db import config
from adce.seed.generate import FIXTURE_ACTIVE

with psycopg.connect(config.superuser_dsn()) as conn:
    artefact, status = conn.execute(
        "UPDATE consent.consent_artefact a SET status = 'WITHDRAWN'"
        " FROM consent.data_principal p WHERE p.principal_id = a.principal_id"
        " AND p.cm_handle = %s AND a.status = 'ACTIVE' RETURNING a.artefact_id, a.status",
        (FIXTURE_ACTIVE,)).fetchone() or (None, None)
print(f"withdrawn: {FIXTURE_ACTIVE} artefact {artefact} -> {status}" if artefact
      else f"{FIXTURE_ACTIVE} has no ACTIVE artefact; run `make seed` to reset")
