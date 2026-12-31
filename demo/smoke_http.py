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
Then the audit chain (M5): POST /v1/audit/verify reports the whole chain
valid, and GET /v1/audit/head returns the head the database's trigger
recorded. Finally the anchors: the withdrawal's response carries an anchor
the container wrote to the anchor store before responding, and
POST /v1/audit/verify reports that anchor valid and nothing after it. The
container is configured for anchoring by docker-compose.yml, so a container
built before anchoring existed fails these two checks, which is the point.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "panels"))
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
    anchor_response = body.get("auditAnchor") or {}
    check("the withdrawal's response carries an anchor written before it responded",
          anchor_response.get("status") == "anchored" and anchor_response.get("reason") == "withdrawal",
          f"{anchor_response}")

    with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
        conn.execute(f"SET LOCAL app.purpose = '{lc.PURPOSE}'")
        n = conn.execute("SELECT count(*) FROM consent.consent_artefact WHERE lineage_id = %s"
                         " AND status = 'ACTIVE'", (lineage,)).fetchone()[0]
    check("after the withdrawal the lineage has no ACTIVE artefact", n == 0, f"{n} active")

    with psycopg.connect(config.owner_dsn()) as conn:
        events = conn.execute("SELECT count(*) FROM consent.consent_event").fetchone()[0]
        trigger_head = conn.execute("SELECT hash, event_id FROM consent.audit_chain_head").fetchone()
    status, verified = lc.http("POST", "/v1/audit/verify")
    check("POST /v1/audit/verify: 200, valid, every event checked",
          status == 200 and verified.get("valid") is True and verified.get("entriesChecked") == events,
          f"{status} {verified}")
    anchors = verified.get("anchors") or {}
    check("POST /v1/audit/verify: the anchors are valid and the withdrawal's anchor is the last",
          anchors.get("valid") is True and anchors.get("anchorsChecked", 0) >= 1
          and (anchors.get("lastAnchor") or {}).get("chainPosition") == anchor_response.get("chainPosition")
          and anchors.get("entriesAfterLastAnchor") == 0, f"{anchors}")
    status, head = lc.http("GET", "/v1/audit/head")
    check("GET /v1/audit/head: 200, equal to the head the trigger recorded",
          status == 200 and (head.get("latestHash"), head.get("latestEventId")) == tuple(trigger_head),
          f"{status} {head}")

    print(f"{sum(results)} of {len(results)} checks passed against {lc.API}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
