"""Verification against the PostgreSQL registry (consent.consent_manager and
consent.consent_artefact), using the committed signing vectors' Consent
Managers, inserted in a rolled-back transaction."""

import uuid

import pytest

from adce.ingest.signing import PgRegistry, Rejected, verify
from tests.unit.test_signing_vectors import DATA, VECTORS


@pytest.fixture
def registry(owner_conn, seeded):
    with owner_conn.transaction(force_rollback=True):
        for cm in DATA["registry"]["consent_managers"]:
            owner_conn.execute(
                "INSERT INTO consent.consent_manager (cm_id, name, registration_no,"
                " public_key_pem, sig_alg, key_valid_from, key_valid_to)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (cm["cm_id"], "vector CM", f"VEC-{cm['cm_id'][:8]}", cm["public_key_pem"],
                 cm["sig_alg"], cm["key_valid_from"], cm["key_valid_to"]),
            )
        principal = uuid.uuid4()
        owner_conn.execute(
            "INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)",
            (principal, f"vec-{principal}"),
        )
        for artefact_id, cm_id in DATA["registry"]["artefact_issuers"].items():
            owner_conn.execute(
                """
                INSERT INTO consent.consent_artefact
                  (artefact_id, principal_id, fiduciary_id, cm_id, consent_start, consent_expiry,
                   data_life_days, source_doc_id, content_digest)
                SELECT %s, %s, (SELECT fiduciary_id FROM consent.data_fiduciary LIMIT 1), %s,
                       now(), now() + interval '1 year', 365, 'vector', repeat('0', 64)
                """,
                (artefact_id, principal, cm_id),
            )
        yield PgRegistry(owner_conn)


@pytest.mark.parametrize("vector_id", ["V1", "V2", "V20", "V22", "V23"])
def test_valid_vectors_verify_against_the_database_registry(registry, vector_id):
    verify(VECTORS[vector_id]["raw"], registry)


@pytest.mark.parametrize("vector_id", ["V10", "V11", "V12", "V13", "V25", "V27", "V45", "V46"])
def test_refused_vectors_are_refused_by_the_database_registry(registry, vector_id):
    vector = VECTORS[vector_id]
    with pytest.raises(Rejected) as caught:
        verify(vector["raw"], registry)
    assert (caught.value.code, caught.value.step) == (vector["expected"], vector["step"])
