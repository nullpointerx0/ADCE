# Flow: signed ingestion, before evidence is accepted or projected.
# Reads: document bytes and a registry of issuer keys and known codes.
# Writes: verification does not write PostgreSQL or MongoDB.
# Security: the registered key and issuer determine whether a document is trusted.
# Demo: Signed ingestion.
"""Document verification, docs/SIGNING.md.

``verify`` runs SIGNING.md section 3's steps 1 to 8b in order and either
returns the verified document or raises ``Rejected`` with the stable error
code and the step that refused it. It writes nothing: storing evidence and
projecting it is ingestion's job, and happens only after this returns.

The signing input is ``"adce-v1:" || docType || ":" || JCS(document without
"signature")``. JCS is RFC 8785, via the ``rfc8785`` package, tested against
the RFC's own vectors in tests/unit/test_jcs.py. Algorithms are the JOSE ones
their names denote (RFC 7518): RS256 is RSASSA-PKCS1-v1_5 with SHA-256, ES256
is ECDSA on P-256 with SHA-256 and a 64-byte R||S signature. The signature
value is base64url without padding.
"""

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from typing import Any, Protocol

import jsonschema
import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

FORMAT_PREFIX = "adce-v1"
DOC_TYPES = {"CONSENT_ARTEFACT": "consent_artefact", "CONSENT_WITHDRAWAL": "consent_withdrawal"}
ALGORITHMS = ("RS256", "ES256")

# Stable codes, API.md section 4 and SIGNING.md section 7.
HTTP_STATUS = {
    "SCHEMA_INVALID": 422,
    "UNKNOWN_CM": 422,
    "SIGNATURE_INVALID": 422,
    "WITHDRAWAL_ISSUER_MISMATCH": 422,
    "CROSS_ISSUER_SUPERSESSION": 422,
    "ARTEFACT_NOT_FOUND": 404,
    "UNKNOWN_PURPOSE": 422,
    "UNKNOWN_CATEGORY": 422,
}


class Rejected(Exception):
    # ``step`` is SIGNING.md section 3's label: an int, or "8b".
    """Carries the stable error code, verification step and HTTP status for a refused document. It is
    an exception, not a database operation."""
    def __init__(self, code: str, step: int | str, detail: str):
        super().__init__(f"{code} at step {step}: {detail}")
        self.code, self.step, self.detail = code, step, detail
        self.http_status = HTTP_STATUS[code]


@dataclass(frozen=True)
class CmKey:
    """Holds a registered manager ID, signing algorithm, public key and validity interval. It is an in-
    memory record and does not write data."""
    cm_id: str
    sig_alg: str
    public_key_pem: str
    key_valid_from: datetime
    key_valid_to: datetime | None


class Registry(Protocol):
    """Where verification reads keys and issuers from, never from the document.

    Viva: Defines the key, issuer, purpose and category lookups used during verification.
    Implementations may read PostgreSQL; the interface itself writes nothing."""

    def consent_manager(self, cm_id: str) -> CmKey | None:
        """Take a manager ID and return its key record or None. The lookup supplies a trusted key instead of accepting one from the document."""
        ...

    def artefact_issuer(self, artefact_id: str) -> str | None:
        """Take an artefact ID and return its issuer ID or None. This lets verification check the issuer of a withdrawal or supersession."""
        ...

    def unknown_purposes(self, codes: list[str]) -> list[str]:
        """Take purpose codes and return those absent from the registry. It does not create new purpose rows."""
        ...

    def unknown_categories(self, codes: list[str]) -> list[str]:
        """Take category codes and return those absent from the registry. It does not create new category rows."""
        ...


@dataclass(frozen=True)
class Verified:
    """Holds the checked document, its type, issuer and canonical signing bytes. Creating it does not
    write a database."""
    doc_type: str
    document: dict[str, Any]
    cm_id: str
    signing_input: bytes

    @property
    def content_digest(self) -> str:
        """sha256 of the signing input: the canonical document without its
        signature. ES256 signatures are randomised, so a digest that included
        the signature would call a re-signed identical artefact a conflict.

        Viva: Return the SHA-256 digest of the canonical signing bytes. It does not access a
        database and excludes randomized signature bytes."""
        return hashlib.sha256(self.signing_input).hexdigest()


def signing_input(document: dict[str, Any]) -> bytes:
    """Take a document and return its domain-prefixed canonical bytes without the signature field.
    Canonicalization errors propagate; no database is accessed."""
    unsigned = {k: v for k, v in document.items() if k != "signature"}
    prefix = f"{FORMAT_PREFIX}:{document['docType']}:".encode()
    return prefix + rfc8785.dumps(unsigned)


def b64url_decode(value: str) -> bytes:
    """Strict base64url without padding: one encoding per byte string.

    Viva: Take a base64url string and return decoded bytes. Raise ValueError for invalid or
    noncanonical encoding. No database is accessed."""
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("not base64url") from exc
    if b64url_encode(decoded) != value:
        raise ValueError("non-canonical base64url")
    return decoded


def b64url_encode(data: bytes) -> str:
    """Take bytes and return unpadded base64url text. This in-memory conversion does not access a database."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _no_duplicate_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    names = [name for name, _ in pairs]
    if len(names) != len(set(names)):
        raise ValueError(f"duplicate member names: {sorted({n for n in names if names.count(n) > 1})}")
    return dict(pairs)


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def _parse(raw: bytes | str) -> dict[str, Any]:
    """Step 1. Duplicate member names are refused: Python's json would keep
    the last value silently, and a different parser reading the stored
    evidence could then see a different document from the one verified."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        document = json.loads(
            text, object_pairs_hook=_no_duplicate_members, parse_constant=_refuse_constant
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise Rejected("SCHEMA_INVALID", 1, f"not a JSON document: {exc}") from exc
    if not isinstance(document, dict):
        raise Rejected("SCHEMA_INVALID", 1, "document is not a JSON object")
    return document


def _validator(doc_type: str) -> jsonschema.Draft202012Validator:
    # Built per call: nothing in src/adce caches (DECISIONS.md D6).
    name = f"{DOC_TYPES[doc_type]}.json"
    schema = json.loads(resources.files("adce.ingest").joinpath("schemas", name).read_text())
    return jsonschema.Draft202012Validator(schema)


def _no_floats(value: Any) -> bool:
    if isinstance(value, float):
        return False
    if isinstance(value, dict):
        return all(_no_floats(v) for v in value.values())
    if isinstance(value, list):
        return all(_no_floats(v) for v in value)
    return True


# C0, DEL and C1. PostgreSQL text cannot hold U+0000, and the rest are
# invisible in output. Searched, not anchored: Python's "$" matches before a
# trailing newline, so every anchored pattern in the schemas admits one, and
# this is what refuses it (SIGNING.md section 6a item 10).
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _no_controls(value: Any) -> bool:
    if isinstance(value, str):
        return _CONTROL.search(value) is None
    if isinstance(value, dict):
        return all(_no_controls(v) for v in value.values())
    if isinstance(value, list):
        return all(_no_controls(v) for v in value)
    return True


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _validate_schema(document: dict[str, Any]) -> str:
    """Step 3. No unknown members, no explicit nulls, every type exact."""
    doc_type = document.get("docType")
    if doc_type not in DOC_TYPES:
        raise Rejected("SCHEMA_INVALID", 3, f"unknown docType {doc_type!r}")
    errors = sorted(_validator(doc_type).iter_errors(document), key=lambda e: list(e.path))
    if errors:
        e = errors[0]
        where = "/".join(str(p) for p in e.path) or "(document)"
        raise Rejected("SCHEMA_INVALID", 3, f"{where}: {e.message}")
    if not _no_floats(document):
        raise Rejected("SCHEMA_INVALID", 3, "numbers must be integers")
    if not _no_controls(document):
        raise Rejected("SCHEMA_INVALID", 3, "a string member contains a control character")
    # One encoding per signature: padding is refused by the schema pattern,
    # non-zero trailing bits here, so neither reaches the signature check.
    try:
        b64url_decode(document["signature"]["value"])
    except ValueError as exc:
        raise Rejected("SCHEMA_INVALID", 3, "signature.value is not canonical base64url") from exc
    # Anything JCS refuses (a lone surrogate, an integer beyond 2**53) is a
    # malformed document, refused here rather than escaping from step 6.
    try:
        rfc8785.dumps({k: v for k, v in document.items() if k != "signature"})
    except rfc8785.CanonicalizationError as exc:
        raise Rejected("SCHEMA_INVALID", 3, f"not canonicalisable: {exc}") from exc
    try:
        times = {k: _timestamp(document[k])
                 for k in ("consentStart", "consentExpiry", "issuedAt") if k in document}
    except ValueError as exc:
        raise Rejected("SCHEMA_INVALID", 3, f"invalid timestamp: {exc}") from exc
    if doc_type == "CONSENT_ARTEFACT":
        if times["consentExpiry"] <= times["consentStart"]:
            raise Rejected("SCHEMA_INVALID", 3, "consentExpiry is not after consentStart")
        codes = [p["code"] for p in document["purposes"]]
        if len(codes) != len(set(codes)):
            raise Rejected("SCHEMA_INVALID", 3, "duplicate purpose codes")
    return doc_type


# Use the registered key and algorithm; the document cannot choose its own verification key.
def _check_signature(key: CmKey, document: dict[str, Any], message: bytes) -> None:
    """Step 6, with the algorithm and key from the registry entry only."""
    signed_at = _timestamp(
        document["consentStart"] if document["docType"] == "CONSENT_ARTEFACT"
        else document["issuedAt"]
    )
    # Outside the key's validity window is SIGNATURE_INVALID, not a code of
    # its own: distinguishing them would tell a caller which keys exist.
    if signed_at < key.key_valid_from or (key.key_valid_to and signed_at >= key.key_valid_to):
        raise Rejected("SIGNATURE_INVALID", 6, "signature does not verify")
    try:
        signature = b64url_decode(document["signature"]["value"])
        public_key = serialization.load_pem_public_key(key.public_key_pem.encode())
        if key.sig_alg == "RS256":
            if not isinstance(public_key, rsa.RSAPublicKey):
                raise ValueError("registered key is not RSA")
            public_key.verify(signature, message, padding.PKCS1v15(), hashes.SHA256())
        elif key.sig_alg == "ES256":
            if not (isinstance(public_key, ec.EllipticCurvePublicKey)
                    and isinstance(public_key.curve, ec.SECP256R1)):
                raise ValueError("registered key is not P-256")
            if len(signature) != 64:
                raise ValueError("ES256 signature is not 64 bytes of R||S")
            der = encode_dss_signature(int.from_bytes(signature[:32]), int.from_bytes(signature[32:]))
            public_key.verify(der, message, ec.ECDSA(hashes.SHA256()))
        else:
            raise ValueError(f"unsupported algorithm {key.sig_alg!r}")
    except (InvalidSignature, ValueError) as exc:
        raise Rejected("SIGNATURE_INVALID", 6, "signature does not verify") from exc


# Validate the signed document and issuer before returning it to the ingestion service.
def verify(raw: bytes | str, registry: Registry) -> Verified:
    """Take raw document bytes or text and a registry. Return Verified or raise Rejected for failed
    schema, signature, issuer or registry checks. A PostgreSQL-backed registry performs reads; this
    function writes neither database."""
    document = _parse(raw)  # 1
    signature = document.get("signature")
    if isinstance(signature, dict) and "alg" in signature:  # 2
        raise Rejected("SCHEMA_INVALID", 2, "signature.alg is not accepted; the registry decides")
    doc_type = _validate_schema(document)  # 3
    cm_id = document["consentManager"]["cmId"]
    key = registry.consent_manager(cm_id)  # 4, 5
    if key is None:
        raise Rejected("UNKNOWN_CM", 4, f"no registered Consent Manager {cm_id}")
    message = signing_input(document)
    _check_signature(key, document, message)  # 6

    if doc_type == "CONSENT_WITHDRAWAL":  # 7
        issuer = registry.artefact_issuer(document["targetArtefactId"])
        if issuer is None:
            raise Rejected("ARTEFACT_NOT_FOUND", 7, "withdrawal targets an unknown artefact")
        if issuer != cm_id:
            raise Rejected("WITHDRAWAL_ISSUER_MISMATCH", 7,
                           "withdrawal is not from the artefact's Consent Manager")
    elif "supersedes" in document:  # 8
        issuer = registry.artefact_issuer(document["supersedes"])
        if issuer is None:
            raise Rejected("ARTEFACT_NOT_FOUND", 8, "supersedes an unknown artefact")
        if issuer != cm_id:
            raise Rejected("CROSS_ISSUER_SUPERSESSION", 8,
                           "supersedes an artefact from another Consent Manager")
    if doc_type == "CONSENT_ARTEFACT":  # 8b, after the signature: only an
        # authenticated Consent Manager learns what this fiduciary registers.
        unknown = registry.unknown_purposes([p["code"] for p in document["purposes"]])
        if unknown:
            raise Rejected("UNKNOWN_PURPOSE", "8b", f"unregistered purposes {unknown}")
        unknown = registry.unknown_categories(document["categories"])
        if unknown:
            raise Rejected("UNKNOWN_CATEGORY", "8b", f"unregistered categories {unknown}")
    return Verified(doc_type, document, cm_id, message)


def sign(document: dict[str, Any], private_key: Any, sig_alg: str) -> dict[str, Any]:
    """Return ``document`` with ``signature.value`` set. For the simulated
    Consent Managers in tests and the seed; the server never signs.

    Viva: Take a document, private key and algorithm and return a signed copy. Unsupported
    algorithms raise ValueError. This test/seed helper does not write a database."""
    message = signing_input(document)
    if sig_alg == "RS256":
        raw = private_key.sign(message, padding.PKCS1v15(), hashes.SHA256())
    elif sig_alg == "ES256":
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

        r, s = decode_dss_signature(private_key.sign(message, ec.ECDSA(hashes.SHA256())))
        raw = r.to_bytes(32) + s.to_bytes(32)
    else:
        raise ValueError(f"unsupported algorithm {sig_alg!r}")
    return {**{k: v for k, v in document.items() if k != "signature"},
            "signature": {"value": b64url_encode(raw)}}


class InMemoryRegistry:
    """Holds supplied keys, issuers and allowed codes for verification without database access."""
    def __init__(self, keys: list[CmKey], issuers: dict[str, str],
                 purposes: list[str], categories: list[str]):
        self._keys = {k.cm_id: k for k in keys}
        self._issuers = dict(issuers)
        self._purposes, self._categories = set(purposes), set(categories)

    def consent_manager(self, cm_id: str) -> CmKey | None:
        """Look up a manager ID in memory and return its key record or None. No database is accessed."""
        return self._keys.get(cm_id)

    def artefact_issuer(self, artefact_id: str) -> str | None:
        """Look up an artefact ID in memory and return its issuer or None. No database is accessed."""
        return self._issuers.get(artefact_id)

    def unknown_purposes(self, codes: list[str]) -> list[str]:
        """Return the requested codes absent from the in-memory purpose set. No database is accessed."""
        return [c for c in codes if c not in self._purposes]

    def unknown_categories(self, codes: list[str]) -> list[str]:
        """Return the requested codes absent from the in-memory category set. No database is accessed."""
        return [c for c in codes if c not in self._categories]


class PgRegistry:
    """Reads consent.consent_manager and consent.consent_artefact.

    Viva: Wraps a PostgreSQL connection for trusted key, issuer, purpose and category reads. Its
    lookup methods do not write data."""

    def __init__(self, conn):
        self._conn = conn

    def consent_manager(self, cm_id: str) -> CmKey | None:
        """Read the requested manager and public key from PostgreSQL; return CmKey or None. No rows are
        written."""
        row = self._conn.execute(
            "SELECT cm_id::text, sig_alg, public_key_pem, key_valid_from, key_valid_to"
            " FROM consent.consent_manager WHERE cm_id = %s",
            (cm_id,),
        ).fetchone()
        return CmKey(*row) if row else None

    def artefact_issuer(self, artefact_id: str) -> str | None:
        """Read an artefact issuer from PostgreSQL; return its ID or None. No rows are written."""
        row = self._conn.execute(
            "SELECT cm_id::text FROM consent.consent_artefact WHERE artefact_id = %s",
            (artefact_id,),
        ).fetchone()
        return row[0] if row else None

    def unknown_purposes(self, codes: list[str]) -> list[str]:
        """Read registered purposes from PostgreSQL and return requested codes that are missing. No
        rows are written."""
        return self._unknown("consent.purpose", "purpose_code", codes)

    def unknown_categories(self, codes: list[str]) -> list[str]:
        """Read registered categories from PostgreSQL and return requested codes that are missing. No
        rows are written."""
        return self._unknown("consent.data_category", "category_code", codes)

    def _unknown(self, table: str, column: str, codes: list[str]) -> list[str]:
        rows = self._conn.execute(
            f"SELECT c FROM unnest(%s::text[]) WITH ORDINALITY AS u(c, n)"
            f" WHERE NOT EXISTS (SELECT 1 FROM {table} r WHERE r.{column} = u.c) ORDER BY n",
            (codes,),
        ).fetchall()
        return [r[0] for r in rows]
