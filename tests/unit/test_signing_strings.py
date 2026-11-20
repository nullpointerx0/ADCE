"""String members carry no control characters (SIGNING.md section 6a item 10).

Python's ``$`` matches before a trailing newline, and jsonschema searches
patterns, so a pattern written ``^...$`` would admit a value ending in "\\n".
The schemas therefore end every pattern in ``$(?!\\n)``, which means the same
under ECMA-262 and Python, and the control-character rule refuses the newline
independently. Each document here is
validly signed with a throwaway key, so the refusal is the schema's at step 3
and not the signature's at step 6.
"""

import json
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from adce.ingest.signing import CmKey, InMemoryRegistry, Rejected, sign, verify

CM = "0d4b6f2e-1c3a-4e5b-9a7d-2f8e6c1b3a90"
KEY = ec.generate_private_key(ec.SECP256R1())
REGISTRY = InMemoryRegistry(
    [CmKey(CM, "ES256",
           KEY.public_key().public_bytes(serialization.Encoding.PEM,
                                         serialization.PublicFormat.SubjectPublicKeyInfo).decode(),
           datetime(2020, 1, 1, tzinfo=UTC), None)],
    {}, ["LOAN_ASSESSMENT"], ["BANK_TRANSACTIONS"],
)


def artefact(**changes):
    doc = {
        "docType": "CONSENT_ARTEFACT",
        "artefactId": "8f1c2b64-3d5e-4a7f-9b1c-6e2d8a4f0b37",
        "version": 1,
        "consentManager": {"cmId": CM, "handle": "priya@cm"},
        "principal": {"handle": "priya@cm"},
        "fiduciary": {"fiduciaryId": "2a77c3e1-8d4f-4b2a-9e6c-1f5d0b3a7c84"},
        "purposes": [{"code": "LOAN_ASSESSMENT", "text": "Assess a loan application"}],
        "categories": ["BANK_TRANSACTIONS"],
        "consentStart": "2026-10-05T00:00:00Z",
        "consentExpiry": "2027-10-05T00:00:00Z",
        "dataLifeDays": 365,
    }
    doc.update(changes)
    return json.dumps(sign(doc, KEY, "ES256"))


def test_the_base_document_verifies():
    verify(artefact(), REGISTRY)


@pytest.mark.parametrize("changes", [
    {"purposes": [{"code": "LOAN_ASSESSMENT\n", "text": "Assess"}]},
    {"categories": ["BANK_TRANSACTIONS\n"]},
    {"consentExpiry": "2027-10-05T00:00:00Z\n"},
    {"consentManager": {"cmId": CM, "handle": "priya@cm\n"}},
    {"principal": {"handle": "priya\r@cm"}},
    {"purposes": [{"code": "LOAN_ASSESSMENT", "text": "Assess\ta loan"}]},
    {"purposes": [{"code": "LOAN_ASSESSMENT", "text": "Assess \u007f a loan"}]},
    {"purposes": [{"code": "LOAN_ASSESSMENT", "text": "Assess \u0085 a loan"}]},
], ids=["code", "category", "timestamp", "cm-handle", "cr", "tab", "del", "nel"])
def test_a_control_character_anywhere_is_schema_invalid(changes):
    with pytest.raises(Rejected) as caught:
        verify(artefact(**changes), REGISTRY)
    assert (caught.value.code, caught.value.step) == ("SCHEMA_INVALID", 3)


@pytest.mark.parametrize("text", ["no\u00a0break", "\u090b\u0923"])
def test_printable_non_ascii_is_accepted(text):
    # The rule is C0, DEL and C1 only; it is not an ASCII rule.
    verify(artefact(purposes=[{"code": "LOAN_ASSESSMENT", "text": text}]), REGISTRY)


def _patterns(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pattern":
                yield value
            else:
                yield from _patterns(value)
    elif isinstance(node, list):
        for item in node:
            yield from _patterns(item)


SAMPLES = {  # one value each pattern must accept
    "uuid": "8f1c2b64-3d5e-4a7f-9b1c-6e2d8a4f0b37",
    "timestamp": "2026-10-05T00:00:00Z",
    "code": "LOAN_ASSESSMENT",
    "signature": "AbC_-9",
}


@pytest.mark.parametrize("schema", ["consent_artefact.json", "consent_withdrawal.json"])
def test_every_schema_pattern_refuses_a_trailing_newline_by_itself(schema):
    import re
    from importlib import resources

    document = json.loads(resources.files("adce.ingest").joinpath("schemas", schema).read_text())
    patterns = set(_patterns(document))
    assert patterns
    for pattern in patterns:
        accepted = [v for v in SAMPLES.values() if re.search(pattern, v)]
        assert accepted, f"no sample matches {pattern!r}"
        for value in accepted:
            assert re.search(pattern, value + "\n") is None, (pattern, value)


def test_schema_validation_alone_refuses_a_code_ending_in_newline():
    # The schema validator by itself, without the control-character rule.
    from pathlib import Path

    from adce.ingest.signing import _validator

    path = Path(__file__).resolve().parents[1] / "vectors" / "signing" / "vectors.json"
    with open(path, encoding="utf-8") as f:
        vectors = json.load(f)["vectors"]
    document = json.loads(next(v["raw"] for v in vectors if v["id"] == "V1"))
    assert not list(_validator("CONSENT_ARTEFACT").iter_errors(document))
    document["categories"] = [document["categories"][0] + "\n"]
    errors = list(_validator("CONSENT_ARTEFACT").iter_errors(document))
    assert any("does not match" in e.message for e in errors)
