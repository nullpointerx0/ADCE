"""Readable counterexamples, and SQL that reproduces them against the seed.

A model from the solver is a database state: an instant ``t``, a declared
purpose, one governed row, and whatever artefacts, purpose rows and category
rows the solver needed. ``decode`` turns it into plain values. Identifiers
are uninterpreted in the encoding, so each distinct one is given a readable
label (``id1``, ``id2``, ...) and, for the reproduction, a fixed uuid derived
from that label.

``repro_sql`` writes a script that builds the state inside a transaction that
always rolls back, as the bootstrap superuser, re-tagging one existing row of
the governed table, and then evaluates the stored policy expression on that
row. The script records one instant first and writes every time relative to
it, and it evaluates the stored expression with ``clock_timestamp()``
replaced by that instant (and ``now()`` by the transaction instant the model
chose), so a counterexample one second wide, or exactly on a boundary, is
reproduced exactly. That substitution is the only change to the stored text.
The solver may choose a lineage the ``consent_artefact_lineage`` trigger
would not derive, so the script disables that trigger inside its transaction.
"""

import uuid

import z3

from adce.verifier.encode import World

NAMESPACE = uuid.UUID("6d2f4c1e-8a3b-4f5d-9c7e-2b1a0f3e5d47")


def _ids():
    labels: dict = {}

    def label(value) -> str:
        key = str(value)
        if key not in labels:
            labels[key] = f"id{len(labels) + 1}"
        return labels[key]
    return label


def _plain(model, expr, label):
    value = model.eval(expr, model_completion=True)
    if z3.is_int_value(value):
        return value.as_long()
    if z3.is_rational_value(value):
        return str(value.as_decimal(6)).rstrip("?")
    if z3.is_string_value(value):
        return value.as_string()
    if z3.is_true(value) or z3.is_false(value):
        return z3.is_true(value)
    if value.sort().name() == "Status":
        return str(value)
    return label(value)


def decode(model, world: World, table: str, category: str, role: str) -> dict:
    label = _ids()
    t = model.eval(world.t, model_completion=True).as_long()
    purpose_null = z3.is_true(model.eval(world.purpose_null, model_completion=True))
    state = {
        "t": t,
        "role": role,
        "declared_purpose": None if purpose_null else
        model.eval(world.purpose, model_completion=True).as_string(),
        "table": f"app.{table}",
        "table_category": category,
        "row": {},
        "artefacts": [],
        "artefact_purpose": [],
        "artefact_category": [],
    }
    tx = model.eval(world.t_tx, model_completion=True).as_long()
    if tx != t:
        state["t_tx"] = tx
    for column, value in sorted(world.row_columns().items()):
        null = z3.is_true(model.eval(value.null, model_completion=True))
        state["row"][column] = None if null else _plain(model, value.expr, label)
        if value.kind == "time" and not null:
            state["row"][column + "_minus_t"] = state["row"][column] - t
    groups = {"consent_artefact": "artefacts", "artefact_purpose": "artefact_purpose",
              "artefact_category": "artefact_category", "consent_artefact_history": "artefact_versions",
              "artefact_purpose_history": "purpose_versions", "artefact_category_history": "category_versions"}
    for table_name, key in groups.items():
        if key not in state:
            state[key] = []
        universe = model.get_universe(world.sorts[table_name]) or []
        used = {c: f for (tn, c), f in world._functions.items() if tn == table_name}
        for element in universe:
            record = {c: _plain(model, f[0](element), label) for c, f in sorted(used.items())}
            if table_name == "consent_artefact":
                for c in ("consent_start", "consent_expiry"):
                    if c in record:
                        record[c + "_minus_t"] = record[c] - t
            state[key].append(record)
    state["explanation"] = explain(state)
    return state


def explain(state: dict) -> str:
    """One sentence on what the state is, for a human reading the report."""
    parts = [f"row of {state['table']} with lineage {state['row'].get('lineage_id')}"]
    p = state["declared_purpose"]
    parts.append("no purpose declared" if p is None else f"purpose {p!r}")
    for a in state["artefacts"]:
        bits = [f"artefact {a.get('artefact_id')} in lineage {a.get('lineage_id')}"]
        if "status" in a:
            bits.append(f"status {a['status']}")
        if "consent_start_minus_t" in a:
            bits.append(f"window t{a['consent_start_minus_t']:+d}s to t{a['consent_expiry_minus_t']:+d}s")
        if "data_life_days" in a:
            bits.append(f"data life {a['data_life_days']} days")
        parts.append(", ".join(bits))
    if "collected_at_minus_t" in state["row"]:
        parts.append(f"row collected at t{state['row']['collected_at_minus_t']:+d}s")
    return "; ".join(parts)


def _uuid(label_value) -> str:
    return str(uuid.uuid5(NAMESPACE, str(label_value)))


CLOCK = "(SELECT t FROM counterexample_clock)"


def _at(offset_seconds) -> str:
    return f"{CLOCK} + make_interval(secs => {int(offset_seconds)})"


def repro_sql(state: dict, policy_text: str, key_column: str) -> str:
    """A script reproducing ``state`` against the seeded database."""
    table = state["table"]
    lines = [
        "-- Counterexample reproduction, generated by adce.verifier.counterexample.",
        "-- Run as the bootstrap superuser. Everything is rolled back at the end.",
        "BEGIN;",
        "ALTER TABLE consent.consent_artefact DISABLE TRIGGER consent_artefact_lineage;",
        "-- The evaluation instant t of the counterexample; every time below is relative to it.",
        "CREATE TEMP TABLE counterexample_clock AS SELECT clock_timestamp() AS t;",
    ]
    codes = {r.get("purpose_code") for r in state["artefact_purpose"]} - {None}
    for code in sorted(codes):
        lines.append(f"INSERT INTO consent.purpose VALUES ('{code}', 'counterexample', 1)"
                     " ON CONFLICT DO NOTHING;")
    cats = {r.get("category_code") for r in state["artefact_category"]} - {None}
    for code in sorted(cats):
        lines.append(f"INSERT INTO consent.data_category (category_code, description)"
                     f" VALUES ('{code}', 'counterexample') ON CONFLICT DO NOTHING;")
    row = dict(state["row"])
    artefacts = list(state["artefacts"])
    if not row.get("artefact_id"):
        # The proof did not need the row's evidence tag, but the composite
        # foreign key does: give it an artefact of the row's lineage.
        row["artefact_id"] = "row-evidence"
    if not any(
            a.get("artefact_id") == row["artefact_id"] and a.get("lineage_id") == row["lineage_id"]
            for a in artefacts):
        # The row's evidence tag must name an artefact of its lineage (the
        # composite foreign key). One that is SUPERSEDED changes no predicate.
        artefacts.append({"artefact_id": row["artefact_id"], "lineage_id": row["lineage_id"],
                          "status": "SUPERSEDED", "consent_start_minus_t": -86400,
                          "consent_expiry_minus_t": 86400, "data_life_days": 1,
                          "_added": True})
    for a in artefacts:
        start = a.get("consent_start_minus_t", -86400)
        expiry = a.get("consent_expiry_minus_t", 86400)
        lines.append(
            "INSERT INTO consent.consent_artefact (artefact_id, principal_id, fiduciary_id, cm_id,"
            " consent_start, consent_expiry, data_life_days, status, lineage_id, source_doc_id,"
            " content_digest)"
            f" SELECT '{_uuid(a.get('artefact_id', 'unnamed'))}', principal_id,"
            " (SELECT fiduciary_id FROM consent.data_fiduciary LIMIT 1),"
            " (SELECT cm_id FROM consent.consent_manager LIMIT 1),"
            f" {_at(start)}, {_at(expiry)}, {a.get('data_life_days', 1)},"
            f" '{a.get('status', 'ACTIVE')}', '{_uuid(a.get('lineage_id', 'unnamed'))}',"
            " 'counterexample', repeat('0', 64) FROM consent.data_principal LIMIT 1;"
            + ("  -- added: the row's evidence artefact" if a.get("_added") else ""))
    for r in state["artefact_purpose"]:
        lines.append(f"INSERT INTO consent.artefact_purpose VALUES ('{_uuid(r.get('artefact_id'))}',"
                     f" '{r.get('purpose_code')}') ON CONFLICT DO NOTHING;")
    for r in state["artefact_category"]:
        lines.append(f"INSERT INTO consent.artefact_category VALUES ('{_uuid(r.get('artefact_id'))}',"
                     f" '{r.get('category_code')}') ON CONFLICT DO NOTHING;")
    sets = [f"artefact_id = '{_uuid(row['artefact_id'])}'",
            f"lineage_id = '{_uuid(row.get('lineage_id'))}'"]
    if "collected_at_minus_t" in row:
        sets.append(f"collected_at = {_at(row['collected_at_minus_t'])}")
    lines.append(f"CREATE TEMP TABLE counterexample_row AS SELECT min({key_column}) AS k FROM {table};")
    lines.append(f"UPDATE {table} SET {', '.join(sets)}"
                 f" WHERE {key_column} = (SELECT k FROM counterexample_row);")
    purpose = state["declared_purpose"]
    if purpose is None:
        lines.append("-- No purpose declared: app.purpose stays unset in this session.")
    else:
        lines.append(f"SET LOCAL app.purpose = '{purpose}';")
    alias = table.split(".")[1]
    evaluated = policy_text.replace("clock_timestamp()", CLOCK)
    tx = state.get("t_tx", state["t"]) - state["t"]
    for fn in ("now()", "transaction_timestamp()", "statement_timestamp()"):
        evaluated = evaluated.replace(fn, _at(tx))
    lines.append("-- The stored policy expression, with clock_timestamp() read as the instant t.")
    lines.append(f"SELECT ({evaluated}) AS policy_admits_row"
                 f" FROM {table} {alias} WHERE {key_column} = (SELECT k FROM counterexample_row);")
    lines.append("ROLLBACK;")
    return "\n".join(lines)
