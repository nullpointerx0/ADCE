"""Withdraw fixture-active@testcm's consent through the signed HTTP route.

    python demo/ui/withdraw.py        (make demo-withdraw)

Sends a CONSENT_WITHDRAWAL signed with this clone's test Consent Manager key
to the running API, exactly as a Consent Manager would; the page never
writes consent state itself. Nothing is restarted or invalidated
afterwards: the next query is evaluated against the new state. The erasure
task it creates stays pending until `make worker` runs.

Undo with `make seed`.
"""

import sys
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panels"))
import live_common as lc

from adce.db import config
from adce.seed.generate import FIXTURE_ACTIVE

with psycopg.connect(config.superuser_dsn()) as conn:
    row = conn.execute(
        "SELECT a.artefact_id::text FROM consent.consent_artefact a JOIN consent.data_principal p"
        " USING (principal_id) WHERE p.cm_handle = %s AND a.status = 'ACTIVE'", (FIXTURE_ACTIVE,)).fetchone()
if row is None:
    sys.exit(f"{FIXTURE_ACTIVE} has no ACTIVE artefact; run `make seed` to reset")
cm_id, _, key = lc.consent_manager()
status, body = lc.http("POST", f"/v1/artefacts/{row[0]}/withdraw",
                       lc.signed_bytes(lc.withdrawal(cm_id, FIXTURE_ACTIVE, row[0]), key))
print(f"HTTP {status}: {body}")
sys.exit(0 if status == 202 else 1)
