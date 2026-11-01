"""Replay classification, API.md POST /v1/artefacts and SIGNING.md V14, V15.

An artefact id already stored is a duplicate if the content digest matches
and a conflict if it does not. The digest is over the signing input, which
excludes the signature, so the same artefact re-signed (ES256 signatures are
randomised) is a duplicate, not a conflict. Ingestion (M2) acts on this.
"""

from typing import Literal

Replay = Literal["NEW", "DUPLICATE", "CONFLICT"]


def classify_replay(stored_digest: str | None, received_digest: str) -> Replay:
    if stored_digest is None:
        return "NEW"
    return "DUPLICATE" if stored_digest == received_digest else "CONFLICT"
