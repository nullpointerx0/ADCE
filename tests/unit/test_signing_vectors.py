"""Signature verification against the committed vectors, docs/SIGNING.md section 6.

Runs with no database: the registry comes from the vectors file, which holds
public keys only, so a clean clone can verify and cannot sign. Each negative
vector is checked to fail with its expected code at its expected step, and
its base vector is checked to verify in the same test, so a vector cannot
pass by failing somewhere earlier than intended.
"""

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from adce.ingest.replay import classify_replay
from adce.ingest.signing import CmKey, InMemoryRegistry, Rejected, Verified, verify

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "vectors" / "signing" / "vectors.json").read_text()
)
VECTORS = {v["id"]: v for v in DATA["vectors"]}


def _time(value):
    return datetime.fromisoformat(value) if value else None


def registry() -> InMemoryRegistry:
    keys = [
        CmKey(c["cm_id"], c["sig_alg"], c["public_key_pem"],
              _time(c["key_valid_from"]), _time(c["key_valid_to"]))
        for c in DATA["registry"]["consent_managers"]
    ]
    return InMemoryRegistry(keys, DATA["registry"]["artefact_issuers"],
                            DATA["registry"]["purposes"], DATA["registry"]["categories"])


def outcome(vector_id: str) -> Verified | Rejected:
    try:
        return verify(VECTORS[vector_id]["raw"], registry())
    except Rejected as rejected:
        return rejected


def test_spec_vectors_are_all_present():
    assert {f"V{n}" for n in range(1, 16)} <= set(VECTORS)


def _order(vector_id: str) -> tuple[int, str]:
    return int(re.match(r"V(\d+)", vector_id)[1]), vector_id


@pytest.mark.parametrize("vector_id", sorted(VECTORS, key=_order))
def test_vector(vector_id):
    vector = VECTORS[vector_id]
    result = outcome(vector_id)
    if vector["expected"] == "VERIFIES":
        assert isinstance(result, Verified), f"{vector_id}: {result}"
    else:
        assert isinstance(result, Rejected), f"{vector_id} verified but must be refused"
        assert (result.code, result.step) == (vector["expected"], vector["step"]), result
    if vector["base"] and vector["base"] != vector_id:
        assert isinstance(outcome(vector["base"]), Verified), f"base {vector['base']} must verify"


def test_v5_reordered_document_has_different_bytes_and_the_same_digest():
    assert VECTORS["V5"]["raw"] != VECTORS["V1"]["raw"]
    assert outcome("V5").content_digest == outcome("V1").content_digest


def test_v14_byte_identical_replay_is_a_duplicate():
    # The HTTP half (200, duplicate: true, no new rows) arrives with ingestion in M2.
    original, replay = outcome("V1"), outcome("V14")
    assert classify_replay(original.content_digest, replay.content_digest) == "DUPLICATE"


def test_v15_same_id_different_content_is_a_conflict():
    original, changed = outcome("V1"), outcome("V15")
    assert original.document["artefactId"] == changed.document["artefactId"]
    assert classify_replay(original.content_digest, changed.content_digest) == "CONFLICT"


def test_digest_excludes_the_signature():
    # ES256 signatures are randomised: re-signing V2 must not change its digest.
    v2 = outcome("V2")
    assert v2.signing_input.startswith(b"adce-v1:CONSENT_ARTEFACT:{")
    assert b'"signature"' not in v2.signing_input


def test_new_artefact_id_is_new():
    assert classify_replay(None, "0" * 64) == "NEW"
