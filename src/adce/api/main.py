"""HTTP API, docs/design/API.md.

Built: ``GET /v1/health``; ingestion, ``POST /v1/artefacts`` and
``POST /v1/artefacts/{artefactId}/withdraw`` (SIGNING.md, M2 and M4); and
``GET /v1/artefacts/{artefactId}`` and ``/raw``; ``POST /v1/audit/verify`` and
``GET /v1/audit/head`` (M5). No endpoint returns governed
personal data: reading it goes through SQL under row-level security.
"""

import uuid

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from adce.api import errors as api_errors
from adce.api import replay
from adce.audit import anchor, chain
from adce.db import config
from adce.ingest import evidence, service

app = FastAPI(title="ADCE", version="2.1.0")
api_errors.install(app)  # F2: one answer for a stray integrity error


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


# Larger than any document the schemas admit (every string and array is
# bounded, SIGNING.md section 6a item 10), so nothing valid is refused; an
# oversized body is refused before it is parsed.
MAX_BODY_BYTES = 256 * 1024


def _respond(outcome: service.Outcome) -> JSONResponse:
    body = dict(outcome.body)
    if outcome.status >= 400:
        body.setdefault("traceId", str(uuid.uuid4()))
    return JSONResponse(body, status_code=outcome.status)


async def _body(request: Request) -> bytes | None:
    raw = await request.body()
    return None if len(raw) > MAX_BODY_BYTES else raw


def _too_large() -> JSONResponse:
    return JSONResponse({"error": "SCHEMA_INVALID", "detail": f"body larger than {MAX_BODY_BYTES} bytes",
                         "traceId": str(uuid.uuid4())}, status_code=413)


# M5: walk the audit chain and recompute every hash. A broken chain is a
# finding, not a server error, so both outcomes are 200 (API.md).
@app.post("/v1/audit/verify")
def audit_verify() -> dict:
    with psycopg.connect(config.app_dsn()) as conn:
        result = chain.verify(conn)
        # With the anchor store configured the chain is also checked against every anchor
        # (adce.audit.anchor). The chain's own members are unchanged.
        if config.anchor_verification_configured():
            result = {**result, "anchors": anchor.verify_configured(conn)}
        return result


# The value to anchor outside the database: a hash chain alone cannot detect a
# truncated tail (TESTING.md E4).
@app.get("/v1/audit/head")
def audit_head() -> dict:
    with psycopg.connect(config.app_dsn()) as conn:
        return chain.head(conn)


# F5: was this access authorised at that instant? The enforcement predicate, evaluated over the history (adce.api.replay).
@app.post("/v1/audit/replay")
async def audit_replay(request: Request):
    try:
        body = await request.json()
        return replay.replay(body.get("lineageId"), body.get("purpose"), body.get("category"), body.get("at"),
                             body.get("asRole", replay.AUDITOR))
    except replay.Denied:
        return JSONResponse({"error": "AS_OF_DENIED", "detail": "only the auditor role may ask for a past instant"}, status_code=403)
    except (replay.BadRequest, ValueError) as exc:
        return JSONResponse({"error": "BAD_REQUEST", "detail": str(exc)}, status_code=400)


@app.post("/v1/artefacts")
async def post_artefact(request: Request):
    raw = await _body(request)
    if raw is None:
        return _too_large()
    source = request.client.host if request.client else "unknown"
    return _respond(service.ingest_artefact(raw, source))


@app.post("/v1/artefacts/{artefact_id}/withdraw")
async def post_withdrawal(artefact_id: str, request: Request):
    raw = await _body(request)
    if raw is None:
        return _too_large()
    source = request.client.host if request.client else "unknown"
    return _respond(service.ingest_withdrawal(artefact_id, raw, source))


@app.get("/v1/artefacts/{artefact_id}")
def get_artefact(artefact_id: str):
    with psycopg.connect(config.ingest_dsn()) as conn:
        row = conn.execute(
            "SELECT art.artefact_id::text, p.cm_handle, art.status::text, art.consent_start, art.consent_expiry,"
            " art.data_life_days, art.lineage_id::text, art.supersedes_id::text, art.source_doc_id, art.content_digest,"
            " ARRAY(SELECT purpose_code FROM consent.artefact_purpose ap WHERE ap.artefact_id = art.artefact_id"
            "       ORDER BY 1),"
            " ARRAY(SELECT category_code FROM consent.artefact_category ac WHERE ac.artefact_id = art.artefact_id"
            "       ORDER BY 1)"
            " FROM consent.consent_artefact art JOIN consent.data_principal p USING (principal_id)"
            " WHERE art.artefact_id::text = %s", (artefact_id,)).fetchone()
    if row is None:
        return JSONResponse({"error": "ARTEFACT_NOT_FOUND", "detail": "no such artefact",
                             "traceId": str(uuid.uuid4())}, status_code=404)
    keys = ("artefactId", "principalHandle", "status", "consentStart", "consentExpiry", "dataLifeDays",
            "lineageId", "supersedes", "sourceDocId", "contentDigest", "purposes", "categories")
    body = dict(zip(keys, row))
    for k in ("consentStart", "consentExpiry"):
        body[k] = body[k].isoformat()
    return body


@app.get("/v1/artefacts/{artefact_id}/raw")
def get_raw(artefact_id: str):
    try:
        raw = evidence.fetch_raw(artefact_id)
    except evidence.EvidenceUnavailable:
        return JSONResponse({"error": "EVIDENCE_STORE_UNAVAILABLE", "detail": "evidence store unavailable",
                             "traceId": str(uuid.uuid4())}, status_code=503)
    if raw is None:
        return JSONResponse({"error": "ARTEFACT_NOT_FOUND", "detail": "no stored evidence",
                             "traceId": str(uuid.uuid4())}, status_code=404)
    return Response(content=raw.encode("utf-8"), media_type="application/json")

