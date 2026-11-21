"""Replay (F5, FEATURES_V2.md): was this access authorised at that instant?

    POST /v1/audit/replay   {lineageId, purpose, category, at}   ``at`` is integer epoch seconds or an ISO timestamp

The question is put to the enforcement mechanism itself: a connection as ``adce_auditor`` declares ``app.as_of`` and the
purpose, and counts the lineage's rows in the governed table of that category. The auditor's read policy is the
predicate evaluated over the history of artefact state at that instant, so the verdict comes from the policy that
enforces, not from a reconstruction of it. The answer also names the artefact version the history held then and its
purposes and categories, read from the same history, so a refusal can be explained.

What it cannot say: whether rows that have since been erased were authorised (there is nothing left to evaluate the
policy against; ``rowsVisibleThen`` is then 0 and so is the verdict, which is reported, not guessed), and anything about
an artefact that left ACTIVE before the history began (migration 030's header). A recorded query shape
(``consent.processing_log``) is not what is replayed: nothing writes that table, so the request carries the shape.

A request made on behalf of a role that may not ask for the past (``asRole`` other than ``adce_auditor``) is refused with
403 and recorded as an ``AS_OF_DENIED`` event. That is the only place the denial can be recorded: PostgreSQL has no hook on
SET of a custom setting, and ``adce_app``'s policies have no as-of branch at all, so the setting is inert for it.
"""

import re
import uuid
from datetime import UTC, datetime

import psycopg
from psycopg.types.json import Jsonb

from adce.db import config

AUDITOR = "adce_auditor"
CODE = re.compile(r"[A-Z_]{1,64}")


class Denied(Exception):
    pass


class BadRequest(ValueError):
    pass


def to_epoch(at) -> int:
    if isinstance(at, bool):
        raise BadRequest("at must be epoch seconds or an ISO timestamp")
    if isinstance(at, int):
        return at
    if isinstance(at, str):
        if at.lstrip("-").isdigit():
            return int(at)
        try:
            moment = datetime.fromisoformat(at[:-1] + "+00:00" if at.endswith("Z") else at)
        except ValueError as exc:
            raise BadRequest("at must be epoch seconds or an ISO timestamp") from exc
        return int((moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp())
    raise BadRequest("at must be epoch seconds or an ISO timestamp")


def _record_denied(lineage_id, purpose, category, at, as_role) -> None:
    with psycopg.connect(config.ingest_dsn()) as conn, conn.transaction():
        conn.execute(
            "INSERT INTO consent.consent_event (artefact_id, event_type, actor, payload) VALUES (%s, 'AS_OF_DENIED', %s, %s)",
            (lineage_id, f"replay:{as_role}", Jsonb({"lineageId": str(lineage_id), "purpose": purpose, "category": category,
                                                    "at": at, "asRole": as_role})))


def replay(lineage_id: str, purpose: str, category: str, at, as_role: str = AUDITOR) -> dict:
    try:
        lineage = uuid.UUID(str(lineage_id))
    except ValueError as exc:
        raise BadRequest("lineageId is not a UUID") from exc
    if not CODE.fullmatch(purpose or "") or not CODE.fullmatch(category or ""):
        raise BadRequest("purpose and category are upper-case codes")
    moment = to_epoch(at)
    if as_role != AUDITOR:
        _record_denied(lineage, purpose, category, moment, as_role)
        raise Denied(as_role)
    with psycopg.connect(config.auditor_dsn()) as conn, conn.transaction():
        # Both values are validated above, so they can be written into SET LOCAL (the auditor cannot call set_config).
        conn.execute(f"SET LOCAL app.as_of = '{moment}'")
        conn.execute(f"SET LOCAL app.purpose = '{purpose}'")
        table = conn.execute("SELECT table_name FROM consent.table_category WHERE schema_name = 'app' AND category_code = %s",
                             (category,)).fetchone()
        if table is None:
            raise BadRequest("no governed table holds that category")
        visible = conn.execute(f"SELECT count(*) FROM app.{table[0]} WHERE lineage_id = %s", (lineage,)).fetchone()[0]
        version = conn.execute(
            "SELECT artefact_id::text, status::text, consent_start, consent_expiry FROM consent.consent_artefact_history"
            " WHERE lineage_id = %s AND sys_from <= to_timestamp(%s) AND (sys_to IS NULL OR to_timestamp(%s) < sys_to)"
            " ORDER BY (status = 'ACTIVE') DESC, sys_from DESC LIMIT 1", (lineage, moment, moment)).fetchone()
        purposes = categories = []
        if version:
            held = " AND sys_from <= to_timestamp(%s) AND (sys_to IS NULL OR to_timestamp(%s) < sys_to)"
            purposes = [r[0] for r in conn.execute("SELECT purpose_code FROM consent.artefact_purpose_history WHERE artefact_id = %s"
                                                   + held + " ORDER BY 1", (version[0], moment, moment))]
            categories = [r[0] for r in conn.execute("SELECT category_code FROM consent.artefact_category_history WHERE artefact_id = %s"
                                                     + held + " ORDER BY 1", (version[0], moment, moment))]
    return {"authorised": visible > 0, "at": moment, "rowsVisibleThen": visible, "artefactId": version[0] if version else None,
            "statusThen": version[1] if version else None, "purposesThen": purposes, "categoriesThen": categories,
            "note": "authorised means the enforcement predicate admitted rows of this lineage then; with no rows left it cannot say"}
