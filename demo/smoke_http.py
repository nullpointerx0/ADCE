"""One real HTTP smoke test against the running API container.

    python demo/smoke_http.py            (make smoke-http)

Everything else in the suite drives the routes in-process (FastAPI's
TestClient); this goes over the network to the container `make up` started,
so it also checks the image is current. It lives under demo/ because demo
code never edits tests/. Exit status 0 when every check passes.

Checks, in order: health reports every policy verified; a signed artefact is
accepted (201) and its exact bytes come back from the evidence store; the
same bytes again are a duplicate (200); a tampered copy is refused with
SIGNATURE_INVALID (422) and is not in PostgreSQL; the withdrawal is accepted
(202); and a new adce_app transaction then reads zero rows of the lineage.
"""

import json
import sys

import live_common as lc
import psycopg

from adce.db import config


def main() -> int:
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""), flush=True)

    status, health = lc.http("GET", "/v1/health")
    check("GET /v1/health is 200 with every policy verified",
          status == 200 and health.get("unverifiedPolicies") == 0 and health.get("failedVerifications") == 0
          and health.get("verifiedPolicies", 0) > 0, f"{status} {health}")

    cm_id, fiduciary, key = lc.consent_manager()
    who = lc.handle("smoke")
    doc = lc.artefact(cm_id, fiduciary, who)
    raw = lc.signed_bytes(doc, key)
    status, body = lc.http("POST", "/v1/artefacts", raw)
    check("POST /v1/artefacts, signed: 201", status == 201, f"{status} {body}")
    lineage = body.get("lineageId") if isinstance(body, dict) else None

    status, stored = lc.http("GET", f"/v1/artefacts/{doc['artefactId']}/raw", raw=True)
    check("GET /v1/artefacts/{id}/raw returns the exact bytes sent, byte for byte",
          status == 200 and stored == raw, f"{status}, {len(stored)} bytes back, {len(raw)} sent")

    status, body = lc.http("POST", "/v1/artefacts", raw)
    check("POST the same bytes again: 200 duplicate", status == 200, f"{status} {body}")

    tampered = json.loads(raw)
    tampered["artefactId"] = lc.artefact(cm_id, fiduciary, who)["artefactId"]
    status, body = lc.http("POST", "/v1/artefacts", json.dumps(tampered).encode())
    check("POST a tampered copy: 422 SIGNATURE_INVALID, not stored",
          status == 422 and body.get("error") == "SIGNATURE_INVALID"
          and not lc.stored_in_postgres(tampered["artefactId"]), f"{status} {body}")

    status, body = lc.http("POST", f"/v1/artefacts/{doc['artefactId']}/withdraw",
                           lc.signed_bytes(lc.withdrawal(cm_id, who, doc["artefactId"]), key))
    check("POST /v1/artefacts/{id}/withdraw: 202", status == 202, f"{status} {body}")

    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        conn.execute(f"SET LOCAL app.purpose = '{lc.PURPOSE}'")
        n = conn.execute("SELECT count(*) FROM consent.consent_artefact WHERE lineage_id = %s"
                         " AND status = 'ACTIVE'", (lineage,)).fetchone()[0]
    check("after the withdrawal the lineage has no ACTIVE artefact", n == 0, f"{n} active")

    print(f"{sum(results)} of {len(results)} checks passed against {lc.API}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
