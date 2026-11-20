"""HTTP API. Only the health endpoint exists so far; see docs/API.md."""

import psycopg
from fastapi import FastAPI
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from adce.db import config

app = FastAPI(title="ADCE", version="0.1.0")


# A policy counts as verified only if the text PostgreSQL enforces now is the
# text that was proven: an installed, FAITHFUL policy_version row whose stored
# USING and WITH CHECK equal pg_get_expr of the live policy. A policy edited
# after installation therefore drops back to unverified.
POLICY_COUNTS = """
WITH live AS (
  SELECT n.nspname || '.' || c.relname AS table_name, pol.polname,
         pg_get_expr(pol.polqual, pol.polrelid) AS using_text,
         pg_get_expr(pol.polwithcheck, pol.polrelid) AS check_text
  FROM pg_policy pol
  JOIN pg_class c ON c.oid = pol.polrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'app'
), verified AS (
  SELECT l.* FROM live l
  WHERE EXISTS (
    SELECT 1 FROM consent.policy_version p
    JOIN consent.verification_result v ON v.policy_id = p.policy_id
    WHERE p.table_name = l.table_name AND p.policy_name = l.polname AND p.installed
      AND v.outcome = 'FAITHFUL'
      AND p.policy_ir ->> 'using' IS NOT DISTINCT FROM l.using_text
      AND p.policy_ir ->> 'with_check' IS NOT DISTINCT FROM l.check_text)
), last_attempt AS (
  SELECT max(created_at) AS at FROM consent.policy_version
)
SELECT (SELECT count(*) FROM verified),
       (SELECT count(*) FROM live) - (SELECT count(*) FROM verified),
       (SELECT count(*) FROM consent.policy_version p
          JOIN consent.verification_result v ON v.policy_id = p.policy_id
          WHERE NOT p.installed AND v.outcome <> 'FAITHFUL'
            AND p.created_at = (SELECT at FROM last_attempt))
"""


def _postgres_status() -> tuple[str, int | None, tuple | None]:
    try:
        with psycopg.connect(config.app_dsn(), connect_timeout=3) as conn:
            pending = conn.execute(
                "SELECT count(*) FROM consent.erasure_task WHERE status = 'PENDING'"
            ).fetchone()[0]
            counts = conn.execute(POLICY_COUNTS).fetchone()
        return "up", pending, counts
    except psycopg.Error:
        return "down", None, None


def _mongo_status() -> str:
    try:
        with MongoClient(config.mongo_uri(), serverSelectionTimeoutMS=3000) as client:
            client.admin.command("ping")
        return "up"
    except PyMongoError:
        return "down"


@app.get("/v1/health")
def health() -> dict:
    postgres, pending, counts = _postgres_status()
    verified, unverified, failed = counts if counts else (None, None, None)
    mongo = _mongo_status()
    return {
        "status": "ok" if postgres == mongo == "up" else "degraded",
        "postgres": postgres,
        "mongo": mongo,
        "pendingErasureTasks": pending,
        "verifiedPolicies": verified,
        "unverifiedPolicies": unverified,
        "failedVerifications": failed,
    }
