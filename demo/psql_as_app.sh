#!/usr/bin/env bash
# A psql prompt as adce_app with LOAN_ASSESSMENT declared, for the room.
# The purpose is preset for the session through PGOPTIONS, which any role may
# do for its own session (POLICY_COMPILER.md section 9); the application
# itself declares purposes with SET LOCAL through adce.db.session.
cd "$(dirname "$0")/.." || exit 1
python - <<'PY'
import psycopg
from adce.db import config
from adce.seed.generate import FIXTURE_ACTIVE, FIXTURE_WITHDRAWN
with psycopg.connect(config.superuser_dsn()) as conn:
    q = ("SELECT a.lineage_id FROM consent.consent_artefact a JOIN consent.data_principal p"
         " USING (principal_id) WHERE p.cm_handle = %s AND a.supersedes_id IS NULL")
    withdrawn = conn.execute(q, (FIXTURE_WITHDRAWN,)).fetchone()[0]
    active = conn.execute(q, (FIXTURE_ACTIVE,)).fetchone()[0]
print(f"""
You are adce_app, purpose LOAN_ASSESSMENT. Synthetic data. Try:

  SELECT count(*) FROM app.txn WHERE lineage_id = '{withdrawn}';   -- withdrawn: 0
  SELECT count(*) FROM app.txn WHERE lineage_id = '{active}';   -- active: rows
  SET app.purpose = 'CROSS_SELL';   then the second query again   -- 0
  SET app.purpose = '';             then any query                -- 0
""")
PY
TTY=""
if command -v winpty >/dev/null 2>&1 && [ -t 0 ]; then TTY=winpty; fi
exec $TTY docker compose exec -e PGPASSWORD="${APP_PASSWORD:-devapp}" \
  -e PGOPTIONS="-c app.purpose=LOAN_ASSESSMENT" \
  postgres psql -h localhost -U adce_app -d adce
