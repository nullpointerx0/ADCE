"""Shared by the live demo scripts: the real HTTP API, a signing Consent Manager, fresh rows.

The API is the running container (``ADCE_API_URL``, default
http://127.0.0.1:8000), reached over HTTP with the standard library, so
what the page shows is what a Consent Manager's request gets. Documents are
signed with this clone's test Consent Manager key from ``seed/keys/`` (made
by ``make keys``), whose public half the seed registered.

All data is synthetic. Nothing here edits src, migrations or tests.
"""

import json
import os
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
from cryptography.hazmat.primitives import serialization

from adce.db import config
from adce.ingest import signing
from adce.seed.keys import KEYS_DIR, private_key_file

API = os.environ.get("ADCE_API_URL", "http://127.0.0.1:8000").rstrip("/")
FMT = "%Y-%m-%dT%H:%M:%SZ"
PURPOSE = "LOAN_ASSESSMENT"


def http(method: str, path: str, body: bytes | None = None, raw: bool = False) -> tuple[int, dict | bytes]:
    request = urllib.request.Request(API + path, data=body, method=method,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, data = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, data = exc.code, exc.read()
    if raw:
        return status, data
    try:
        return status, json.loads(data)
    except ValueError:
        return status, data


def consent_manager():
    with psycopg.connect(config.superuser_dsn()) as conn:
        cm_id = conn.execute("SELECT cm_id::text FROM consent.consent_manager"
                             " WHERE registration_no = 'TEST-CM-0001'").fetchone()[0]
        fiduciary = conn.execute("SELECT fiduciary_id::text FROM consent.data_fiduciary LIMIT 1").fetchone()[0]
    key = serialization.load_pem_private_key((KEYS_DIR / private_key_file("test_cm")).read_bytes(), None)
    return cm_id, fiduciary, key


def artefact(cm_id: str, fiduciary: str, handle: str) -> dict:
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=1)
    return {
        "docType": "CONSENT_ARTEFACT", "artefactId": str(uuid.uuid4()), "version": 1,
        "consentManager": {"cmId": cm_id, "handle": handle}, "principal": {"handle": handle},
        "fiduciary": {"fiduciaryId": fiduciary},
        "purposes": [{"code": PURPOSE, "text": "Assess a loan application"}],
        "categories": ["CONTACT_DETAILS", "ACCOUNT_DETAILS", "BANK_TRANSACTIONS", "LOAN_DETAILS"],
        "consentStart": start.strftime(FMT), "consentExpiry": (start + timedelta(days=365)).strftime(FMT),
        "dataLifeDays": 365,
    }


def withdrawal(cm_id: str, handle: str, artefact_id: str) -> dict:
    return {"docType": "CONSENT_WITHDRAWAL", "withdrawalId": str(uuid.uuid4()),
            "targetArtefactId": artefact_id, "consentManager": {"cmId": cm_id, "handle": handle},
            "issuedAt": datetime.now(UTC).replace(microsecond=0).strftime(FMT)}


def signed_bytes(document: dict, key) -> bytes:
    return json.dumps(signing.sign(document, key, "RS256")).encode()


def handle(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}@demo"


def stored_in_postgres(artefact_id: str) -> bool:
    with psycopg.connect(config.superuser_dsn()) as conn:
        return conn.execute("SELECT count(*) FROM consent.consent_artefact WHERE artefact_id = %s",
                            (artefact_id,)).fetchone()[0] == 1


def governed_rows(lineage: str, artefact_id: str, principal_handle: str, txns: int) -> None:
    """Rows for a fresh lineage, written as the superuser standing in for the bank's own load."""
    with psycopg.connect(config.superuser_dsn()) as su, su.transaction():
        principal = su.execute("SELECT principal_id FROM consent.data_principal WHERE cm_handle = %s",
                               (principal_handle,)).fetchone()[0]
        when = datetime.now(UTC) - timedelta(hours=1)
        customer = su.execute(
            "INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id, collected_at)"
            " VALUES (%s, 'Demo Person', '+91-00000-00000', %s, %s, %s) RETURNING customer_id",
            (principal, artefact_id, lineage, when)).fetchone()[0]
        account = su.execute(
            "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id, lineage_id, collected_at)"
            " VALUES (%s, 'SAVINGS', '2026-01-01', %s, %s, %s) RETURNING account_id",
            (customer, artefact_id, lineage, when)).fetchone()[0]
        with su.cursor() as cur:
            cur.executemany(
                "INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id,"
                " collected_at) VALUES (%s, 10.00, %s, 'GROCERY', %s, %s, %s)",
                [(account, when, artefact_id, lineage, when)] * txns)
