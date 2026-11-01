"""Generate the signing test vectors, docs/SIGNING.md section 6.

    python tests/vectors/signing/generate.py

Writes vectors.json next to this file: every document exactly as sent, the
outcome it must produce, the step that must produce it, and the registry to
verify against, with public keys only. The private keys are generated fresh
on each run and never written anywhere, so a clean clone can verify these
signatures but cannot make new ones. Running this again produces new keys
and new signatures; the expected outcomes do not change.

Every negative vector names a base vector that verifies, and differs from it
in the one respect under test, so it fails at exactly its intended step.
"""

import base64
import json
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from adce.ingest.signing import b64url_decode, b64url_encode, sign, signing_input

OUT = Path(__file__).with_name("vectors.json")

CM_A = "0d4b6f2e-1c3a-4e5b-9a7d-2f8e6c1b3a90"  # RS256
CM_B = "7e2c9a1f-5b4d-4c3e-8f6a-1d0b9e8c7a65"  # ES256
CM_C = "3a9f1e7d-2c6b-4f8a-9e1d-5b7c3a2e4f10"  # RS256, key valid 2020-01-01 to 2025-01-01
A1 = "8f1c2b64-3d5e-4a7f-9b1c-6e2d8a4f0b37"  # CM_A's artefact, the base of most vectors
A2 = "c4e8a2f6-7b1d-4e3a-8c5f-0d9b6a3e1f28"  # CM_B's artefact
UNKNOWN = "9b3d7f1a-4e2c-4a6b-8d0f-3c5e1a7b9d42"
FIDUCIARY = "2a77c3e1-8d4f-4b2a-9e6c-1f5d0b3a7c84"


def artefact(artefact_id, cm_id, **changes):
    doc = {
        "docType": "CONSENT_ARTEFACT",
        "artefactId": artefact_id,
        "version": 1,
        "consentManager": {"cmId": cm_id, "handle": "priya@cm"},
        "principal": {"handle": "priya@cm"},
        "fiduciary": {"fiduciaryId": FIDUCIARY},
        "purposes": [{"code": "LOAN_ASSESSMENT", "text": "Assess a loan application"}],
        "categories": ["BANK_TRANSACTIONS"],
        "consentStart": "2026-10-05T00:00:00Z",
        "consentExpiry": "2027-10-05T00:00:00Z",
        "dataLifeDays": 365,
    }
    doc.update(changes)
    return doc


def withdrawal(cm_id, target):
    return {
        "docType": "CONSENT_WITHDRAWAL",
        "withdrawalId": "11c0d9e8-7f6a-4b5c-8d3e-2a1b0c9f8e7d",
        "targetArtefactId": target,
        "consentManager": {"cmId": cm_id, "handle": "priya@cm"},
        "issuedAt": "2026-11-01T09:14:00Z",
    }


def raw(doc):
    """As a Consent Manager might send it: indented, not canonical."""
    return json.dumps(doc, indent=2)


def pem(private_key):
    return private_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


def main():
    key_a = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_b = ec.generate_private_key(ec.SECP256R1())
    key_c = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    vectors = []

    def add(vid, description, document_raw, expected, step=None, base=None):
        vectors.append({"id": vid, "description": description, "base": base,
                        "expected": expected, "step": step, "raw": document_raw})

    v1 = sign(artefact(A1, CM_A), key_a, "RS256")
    add("V1", "valid artefact, RS256", raw(v1), "VERIFIES")
    v2 = sign(artefact(A2, CM_B), key_b, "ES256")
    add("V2", "valid artefact, ES256, second Consent Manager", raw(v2), "VERIFIES")

    flipped = bytearray(b64url_decode(v1["signature"]["value"]))
    flipped[0] ^= 0x01
    add("V3", "V1 with one byte of the signature flipped",
        raw({**v1, "signature": {"value": b64url_encode(bytes(flipped))}}),
        "SIGNATURE_INVALID", 6, "V1")
    add("V4", "V1 with purposes extended after signing",
        raw({**v1, "purposes": v1["purposes"] + [{"code": "CROSS_SELL", "text": "Offer"}]}),
        "SIGNATURE_INVALID", 6, "V1")
    add("V5", "V1 with members reordered and different whitespace; proves JCS is used",
        json.dumps(dict(reversed(list(v1.items()))), separators=(" ,", " : ")), "VERIFIES", None, "V1")
    # Second precision only (SIGNING.md section 6a item 6): a fraction is
    # refused by the schema whether it was added after signing or signed.
    add("V6", "V1 with consentStart rewritten as ...T00:00:00.000Z",
        raw({**v1, "consentStart": "2026-10-05T00:00:00.000Z"}), "SCHEMA_INVALID", 3, "V1")
    # What V6 tested before the fraction was refused: the signature covers the
    # timestamp's bytes. Changed to another valid second-precision value.
    add("V6b", "V1 with consentExpiry changed from ...T00:00:00Z to ...T00:00:01Z",
        raw({**v1, "consentExpiry": "2027-10-05T00:00:01Z"}), "SIGNATURE_INVALID", 6, "V1")
    add("V7", 'V1 with "supersedes": null', raw({**v1, "supersedes": None}),
        "SCHEMA_INVALID", 3, "V1")
    add("V8", "V1 with signature.alg present",
        raw({**v1, "signature": {**v1["signature"], "alg": "RS256"}}), "SCHEMA_INVALID", 2, "V1")
    add("V9", "V1 with an unknown member", raw({**v1, "note": "unsigned"}),
        "SCHEMA_INVALID", 3, "V1")

    w_a = sign(withdrawal(CM_A, A1), key_a, "RS256")
    add("V20", "valid withdrawal by CM A of its own artefact A1", raw(w_a), "VERIFIES")
    add("V10", "V1's signature value on a withdrawal with the same cmId, a known target, "
        "otherwise valid; the domain-separation test",
        raw({**w_a, "signature": v1["signature"]}), "SIGNATURE_INVALID", 6, "V20")

    w_b_own = sign(withdrawal(CM_B, A2), key_b, "ES256")
    add("V21", "valid withdrawal by CM B of its own artefact A2", raw(w_b_own), "VERIFIES")
    add("V11", "withdrawal signed by CM B targeting CM A's artefact",
        raw(sign(withdrawal(CM_B, A1), key_b, "ES256")),
        "WITHDRAWAL_ISSUER_MISMATCH", 7, "V21")

    same_issuer = sign(artefact("5f2a8c1e-9d3b-4e7a-b6f0-1c4d8e2a9b53", CM_A, supersedes=A1),
                       key_a, "RS256")
    add("V22", "valid artefact by CM A superseding its own artefact A1", raw(same_issuer), "VERIFIES")
    add("V12", "artefact from CM B superseding CM A's artefact",
        raw(sign(artefact("6a3b9d2f-0e4c-4f8b-a7c1-2d5e9f3b0c64", CM_B, supersedes=A1),
                 key_b, "ES256")),
        "CROSS_ISSUER_SUPERSESSION", 8, "V2")

    in_window = sign(artefact("7b4c0e3a-1f5d-4a9c-b8d2-3e6f0a4c1d75", CM_C,
                              consentStart="2024-06-01T00:00:00Z"), key_c, "RS256")
    add("V23", "valid artefact by CM C inside its key's validity window", raw(in_window), "VERIFIES")
    add("V13", "artefact signed by CM C's key outside the key's validity window",
        raw(sign(artefact("7b4c0e3a-1f5d-4a9c-b8d2-3e6f0a4c1d75", CM_C), key_c, "RS256")),
        "SIGNATURE_INVALID", 6, "V23")

    add("V14", "byte-identical replay of V1", raw(v1), "VERIFIES", None, "V1")
    add("V15", "same artefactId as V1, different content, validly signed",
        raw(sign(artefact(A1, CM_A, dataLifeDays=730), key_a, "RS256")), "VERIFIES", None, "V1")

    duplicated = raw(v1).replace('"dataLifeDays": 365', '"dataLifeDays": 3650,\n  "dataLifeDays": 365')
    add("V16", "V1 with a duplicated member name", duplicated, "SCHEMA_INVALID", 1, "V1")
    bare = key_a.sign(signing_input(v1)[len("adce-v1:CONSENT_ARTEFACT:"):], padding.PKCS1v15(),
                      hashes.SHA256())
    add("V17", "V1 signed over JCS without the adce-v1:docType: prefix",
        raw({**v1, "signature": {"value": b64url_encode(bare)}}), "SIGNATURE_INVALID", 6, "V1")
    v2_prefix = b"adce-v2:" + signing_input(v1)[len("adce-v1:"):]
    add("V18", "V1 signed with an adce-v2: prefix",
        raw({**v1, "signature": {"value": b64url_encode(
            key_a.sign(v2_prefix, padding.PKCS1v15(), hashes.SHA256()))}}),
        "SIGNATURE_INVALID", 6, "V1")
    # a 2048-bit RSA signature is 256 bytes, so standard base64url ends in "=="
    padded = base64.urlsafe_b64encode(b64url_decode(v1["signature"]["value"])).decode()
    add("V19", "V1 with the signature base64url padded",
        raw({**v1, "signature": {"value": padded}}), "SCHEMA_INVALID", 3, "V1")
    der = key_b.sign(signing_input(v2), ec.ECDSA(hashes.SHA256()))
    add("V24", "V2 with a DER-encoded ES256 signature instead of R||S",
        raw({**v2, "signature": {"value": b64url_encode(der)}}), "SIGNATURE_INVALID", 6, "V2")
    add("V25", "artefact naming an unregistered Consent Manager",
        raw(sign(artefact(A1, UNKNOWN), key_a, "RS256")), "UNKNOWN_CM", 4, "V1")
    add("V26", "artefact with consentExpiry before consentStart",
        raw(sign(artefact(A1, CM_A, consentExpiry="2026-01-01T00:00:00Z"), key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    add("V27", "withdrawal of an unknown artefact",
        raw(sign(withdrawal(CM_A, UNKNOWN), key_a, "RS256")), "ARTEFACT_NOT_FOUND", 7, "V20")
    add("V28", "artefact superseding an unknown artefact",
        raw(sign(artefact("8c5d1f4b-2a6e-4b0d-9c3e-4f7a1b5d2e86", CM_A, supersedes=UNKNOWN),
                 key_a, "RS256")),
        "ARTEFACT_NOT_FOUND", 8, "V22")
    add("V29", "V1 with no signature member", raw({k: v for k, v in v1.items() if k != "signature"}),
        "SCHEMA_INVALID", 3, "V1")

    unicode_text = artefact(
        "9d6e2a5c-3b7f-4c1d-a0e8-5f2b6c9d3e17", CM_A,
        purposes=[{"code": "LOAN_ASSESSMENT",
                   "text": "ऋण आवेदन का"
                           " आकलन, \"quoted\""}],
    )
    # The control character V30 carried until 2026-11-01 is now refused
    # (section 6a item 10). It never distinguished the serialisers: both
    # escape it as \u0001. The raw non-ASCII UTF-8 is what does.
    add("V30", "valid artefact with Devanagari purpose text and a quote; "
        "JCS emits raw UTF-8 where an ASCII-escaping serialiser would not",
        raw(sign(unicode_text, key_a, "RS256")), "VERIFIES")

    sig = v1["signature"]["value"]
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    # 256 bytes in 342 characters leaves 4 unused low bits in the last one
    nonzero_tail = sig[:-1] + alphabet[alphabet.index(sig[-1]) | 0b0001]
    assert b64url_decode(sig) == base64.urlsafe_b64decode(nonzero_tail + "==")
    add("V31", "V1 with a non-canonical base64url signature (non-zero trailing bits)",
        raw({**v1, "signature": {"value": nonzero_tail}}), "SCHEMA_INVALID", 3, "V1")
    add("V32", "V1 with a lone surrogate in the principal handle",
        raw({**v1, "principal": {"handle": "\udead"}}), "SCHEMA_INVALID", 3, "V1")
    add("V33", "artefact with dataLifeDays above 36500",
        raw(sign(artefact(A1, CM_A, dataLifeDays=36501), key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    # Refused by the schema's maximum before JCS sees it: every integer member
    # has a maximum inside JCS's range, so V32 is the vector that reaches JCS.
    add("V34", "V1 with version 2**60, beyond the schema maximum and JCS's integer range",
        raw({**v1, "version": 2**60}), "SCHEMA_INVALID", 3, "V1")
    add("V35", "artefact with consentExpiry \"infinity\", signed",
        raw(sign(artefact(A1, CM_A, consentExpiry="infinity"), key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    add("V36", "artefact with consentExpiry ...T24:00:00Z, signed; the same instant as "
        "the next day's T00:00:00Z, so a second encoding",
        raw(sign(artefact(A1, CM_A, consentExpiry="2027-10-04T24:00:00Z"), key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    add("V37", "artefact whose Consent Manager signed consentStart as ...T00:00:00.000Z",
        raw(sign(artefact(A1, CM_A, consentStart="2026-10-05T00:00:00.000Z"), key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")

    # Strings and arrays are bounded, and no string member holds a control
    # character (section 6a item 10). Each is signed, so the refusal is
    # shown to be the schema's and not the signature's.
    add("V38", "artefact with a NUL in the principal handle, signed",
        raw(sign(artefact(A1, CM_A, principal={"handle": "priya\u0000@cm"}), key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    add("V39", "artefact with a C1 control character (U+009B, CSI) in purpose text, signed",
        raw(sign(artefact(A1, CM_A, purposes=[{"code": "LOAN_ASSESSMENT",
                                              "text": "Assess a loan \u009b application"}]),
                 key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    add("V40", "artefact with a 257-character principal handle, signed",
        raw(sign(artefact(A1, CM_A, principal={"handle": "p" * 254 + "@cm"}), key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    letters = [a + b for a in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" for b in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
    add("V41", "artefact with 33 purposes, signed",
        raw(sign(artefact(A1, CM_A, purposes=[{"code": f"P_{c}", "text": "p"}
                                              for c in letters[:33]]), key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    add("V42", "artefact with 17 categories, signed",
        raw(sign(artefact(A1, CM_A, categories=[f"C_{c}" for c in letters[:17]]),
                 key_a, "RS256")),
        "SCHEMA_INVALID", 3, "V1")
    add("V43", "V1 with a 684-character signature value",
        raw({**v1, "signature": {"value": "A" * 684}}), "SCHEMA_INVALID", 3, "V1")
    # Every anchored pattern admits a trailing newline under Python's "$";
    # the control-character rule is what refuses it.
    add("V44", "artefact whose artefactId ends in a newline, signed",
        raw(sign(artefact(A1 + "\n", CM_A), key_a, "RS256")), "SCHEMA_INVALID", 3, "V1")
    # Step 8b: refused after the signature, before anything is stored.
    add("V45", "artefact naming a purpose this fiduciary has not registered, signed",
        raw(sign(artefact(A1, CM_A, purposes=[{"code": "RESALE", "text": "Sell the data"}]),
                 key_a, "RS256")),
        "UNKNOWN_PURPOSE", "8b", "V1")
    add("V46", "artefact naming a category this fiduciary has not registered, signed",
        raw(sign(artefact(A1, CM_A, categories=["BANK_TRANSACTIONS", "BIOMETRICS"]),
                 key_a, "RS256")),
        "UNKNOWN_CATEGORY", "8b", "V1")

    registry = {
        "consent_managers": [
            {"cm_id": CM_A, "sig_alg": "RS256", "public_key_pem": pem(key_a),
             "key_valid_from": "2020-01-01T00:00:00Z", "key_valid_to": None},
            {"cm_id": CM_B, "sig_alg": "ES256", "public_key_pem": pem(key_b),
             "key_valid_from": "2020-01-01T00:00:00Z", "key_valid_to": None},
            {"cm_id": CM_C, "sig_alg": "RS256", "public_key_pem": pem(key_c),
             "key_valid_from": "2020-01-01T00:00:00Z", "key_valid_to": "2025-01-01T00:00:00Z"},
        ],
        "artefact_issuers": {A1: CM_A, A2: CM_B},
        # What the fiduciary has registered (step 8b); the seed's codes.
        "purposes": ["LOAN_ASSESSMENT", "CROSS_SELL", "FRAUD_MONITORING"],
        "categories": ["CONTACT_DETAILS", "ACCOUNT_DETAILS", "BANK_TRANSACTIONS",
                       "LOAN_DETAILS"],
    }
    OUT.write_text(json.dumps({"registry": registry, "vectors": vectors}, indent=2) + "\n",
                   encoding="utf-8", newline="\n")
    print(f"wrote {len(vectors)} vectors to {OUT}")


if __name__ == "__main__":
    main()
