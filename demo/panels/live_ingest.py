"""Signed ingestion, accepted and refused, over HTTP against the running API.

    python demo/panels/live_ingest.py accept|tamper|wrong-key|replay

Prints one JSON object: what was sent, the API's status and body, and
whether PostgreSQL holds the artefact afterwards (read as the superuser, so
the answer is not filtered). A refused document is never stored in
PostgreSQL (invariant 5).
"""

import json
import sys

import live_common as lc
from cryptography.hazmat.primitives.asymmetric import rsa

CASES = {
    "accept": "a correctly signed artefact",
    "tamper": "the same kind of artefact, signed, then one purpose changed after signing",
    "wrong-key": "an artefact signed with a key the registry does not hold for this Consent Manager",
    "replay": "a correctly signed artefact sent twice",
}


def main(case: str) -> dict:
    cm_id, fiduciary, key = lc.consent_manager()
    doc = lc.artefact(cm_id, fiduciary, lc.handle(f"ingest-{case}"))
    if case == "wrong-key":
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    body = json.loads(lc.signed_bytes(doc, key))
    if case == "tamper":
        body["purposes"][0]["code"] = "CROSS_SELL"
    raw = json.dumps(body).encode()
    sent = [{"request": f"POST {lc.API}/v1/artefacts", "status": None, "response": None}]
    status, response = lc.http("POST", "/v1/artefacts", raw)
    sent[0].update(status=status, response=response)
    if case == "replay":
        status, response = lc.http("POST", "/v1/artefacts", raw)
        sent.append({"request": f"POST {lc.API}/v1/artefacts (same bytes again)",
                     "status": status, "response": response})
    shown = {k: body[k] for k in ("docType", "artefactId", "purposes", "categories", "consentExpiry")}
    shown["signature"] = body["signature"]["value"][:24] + "..."
    return {"case": case, "description": CASES[case], "document": shown, "exchanges": sent,
            "in_postgres": lc.stored_in_postgres(doc["artefactId"])}


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "accept"
    if name not in CASES:
        sys.exit(f"one of {', '.join(CASES)}")
    print(json.dumps(main(name), default=str))
