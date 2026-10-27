"""HTTP API. Only the health endpoint exists so far; see docs/API.md."""

import psycopg
from fastapi import FastAPI
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from adce.db import config

app = FastAPI(title="ADCE", version="0.1.0")


def _postgres_status() -> tuple[str, int | None, int | None]:
    try:
        with psycopg.connect(config.app_dsn(), connect_timeout=3) as conn:
            pending = conn.execute(
                "SELECT count(*) FROM consent.erasure_task WHERE status = 'PENDING'"
            ).fetchone()[0]
            # Policies actually enforcing on governed tables that have no
            # installed, FAITHFUL policy_version behind them. Hand-written
            # policies count as unverified.
            unverified = conn.execute(
                """
                SELECT count(*) FROM pg_policy pol
                JOIN pg_class c ON c.oid = pol.polrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'app'
                  AND NOT EXISTS (
                    SELECT 1 FROM consent.policy_version p
                    JOIN consent.verification_result v ON v.policy_id = p.policy_id
                    WHERE p.table_name = n.nspname || '.' || c.relname
                      AND p.policy_name = pol.polname
                      AND p.installed AND v.outcome = 'FAITHFUL'
                  )
                """
            ).fetchone()[0]
        return "up", pending, unverified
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
    postgres, pending, unverified = _postgres_status()
    mongo = _mongo_status()
    return {
        "status": "ok" if postgres == mongo == "up" else "degraded",
        "postgres": postgres,
        "mongo": mongo,
        "pendingErasureTasks": pending,
        "unverifiedPolicies": unverified,
    }
