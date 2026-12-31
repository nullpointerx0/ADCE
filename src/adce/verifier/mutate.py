"""Mutation testing: the verifier must object to every broken policy.

A verifier that always answers FAITHFUL passes every test on correct input,
so it is validated by breaking things (POLICY_COMPILER.md section 7,
TESTING_V2.md section 5).

**Compiler mutations** change what the renderer emits for one clause of
``app.txn``. Each is installed inside a transaction that always rolls back,
read back from ``pg_policy`` and verified exactly as a real installation is,
and the verdict on the target clause is compared with the expected one.

**Artefact mutations** corrupt an artefact rather than the compiler. They
are caught by signature verification, the document schema or the database,
not by the proof, and each is exercised by the mechanism that catches it.

M11 tests feature F1 and M15 feature F5; both are built. M12 to M14 test feature F4, which is not
built; they stay in the table as deferred (gate decision G2-2, 2026-11-20).

    python -m adce.verifier.mutate            print the table
    python -m adce.verifier.mutate --report   also write bench/evidence/
"""

import argparse
import json
import sys
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from adce.compiler import install, semantics
from adce.db import config
from adce.verifier import verify as verifier

TABLE = "txn"
CATEGORY = "BANK_TRANSACTIONS"
ROW = f"app.{TABLE}"
READ = semantics.authorises_read_sql(ROW, CATEGORY)
CREATE = semantics.authorises_create_sql(ROW, CATEGORY)


def _swap(text: str, old: str, new: str) -> str:
    if old not in text:
        raise AssertionError(f"mutation does not apply: {old!r} not in rendered text")
    return text.replace(old, new)


# Fragments of the rendered text, taken from semantics.py rather than written
# here, so no predicate text exists outside that module (test_policy_source).
PURPOSE = f"({semantics.conjunct_sql(semantics.Condition.PURPOSE_IN_SET, ROW, CATEGORY)})"
WINDOW = f"({semantics.conjunct_sql(semantics.Condition.WITHIN_WINDOW, ROW, CATEGORY)})"
DATA_LIFE = f"({semantics.conjunct_sql(semantics.Condition.WITHIN_DATA_LIFE, ROW, CATEGORY)})"
LINEAGE = f"({semantics.conjunct_sql(semantics.Condition.LINEAGE, ROW, CATEGORY)})"
STATUS = f" AND ({semantics.conjunct_sql(semantics.Condition.STATUS_ACTIVE, ROW, CATEGORY)})"
WINDOW_START = WINDOW.split(" AND ")[0] + ")"
STALE = f"({semantics.conjunct_sql(semantics.Condition.WITHIN_STALE_BOUND, ROW, CATEGORY)}) AND "


@dataclass(frozen=True)
class CompilerMutation:
    id: str
    description: str
    policy: str  # which policy of app.txn is replaced
    clause: tuple  # (role, command, clause) whose verdict is checked
    expected: str
    mutate: object  # function of the PolicySpec, returning the mutated one


def _using(f):
    return lambda spec: replace(spec, using=f(spec.using))


def _check(f):
    return lambda spec: replace(spec, check=f(spec.check))


SELECT = ("adce_app", "SELECT", "USING")
COMPILER = [
    CompilerMutation("M1", "drop the status_active conjunct", "txn_consent", SELECT, verifier.OVER,
                     _using(lambda t: _swap(t, STATUS, ""))),
    CompilerMutation("M2", "drop the purpose_in_set conjunct", "txn_consent", SELECT, verifier.OVER,
                     _using(lambda t: _swap(t, f" AND {PURPOSE}", ""))),
    CompilerMutation("M3", "drop within_data_life", "txn_consent", SELECT, verifier.OVER,
                     _using(lambda t: _swap(t, f" AND {DATA_LIFE}", ""))),
    CompilerMutation("M4", "<= instead of < on consent_expiry", "txn_consent", SELECT, verifier.OVER,
                     _using(lambda t: _swap(t, WINDOW, WINDOW.replace(" < ", " <= ")))),
    CompilerMutation("M5", "compare against the wrong artefact column", "txn_consent", SELECT,
                     verifier.OVER,
                     _using(lambda t: _swap(t, LINEAGE, LINEAGE.replace("a.lineage_id", "a.artefact_id")))),
    CompilerMutation("M6", "spurious extra conjunct amount > 0", "txn_consent", SELECT, verifier.UNDER,
                     _using(lambda t: f"({t}) AND ({ROW}.amount > 0)")),
    CompilerMutation("M7", "NULL purpose matches everything", "txn_consent", SELECT, verifier.OVER,
                     _using(lambda t: _swap(t, PURPOSE, f"{PURPOSE[:-1]} OR {semantics.DECLARED_PURPOSE} IS NULL)"))),
    CompilerMutation("M8", "OR where AND is required between conjuncts", "txn_consent", SELECT,
                     verifier.OVER, _using(lambda t: _swap(t, ") AND (", ") OR ("))),
    CompilerMutation("M9", "consent start without expiry", "txn_consent", SELECT, verifier.OVER,
                     _using(lambda t: _swap(t, WINDOW, WINDOW_START))),
    CompilerMutation("M10", "data life in hours rather than days", "txn_consent", SELECT,
                     verifier.UNDER,
                     _using(lambda t: _swap(t, "days =>", "hours =>"))),
    CompilerMutation("M11", "drop the within_stale_bound conjunct (F1)", "txn_consent", SELECT, verifier.OVER,
                     _using(lambda t: _swap(t, STALE, ""))),
    CompilerMutation("M15", "honour app.as_of for adce_app (its read policy becomes the auditor's)", "txn_consent", SELECT,
                     verifier.OVER, _using(lambda t: semantics.authorises_read_as_of_sql(ROW, CATEGORY))),
    CompilerMutation("M16", "drop the evidence conjunct (condition 7) from create", "txn_app_insert",
                     ("adce_app", "INSERT", "WITH CHECK"), verifier.OVER, _check(lambda t: READ)),
    CompilerMutation("M17", "apply the evidence conjunct to UPDATE as well", "txn_app_update",
                     ("adce_app", "UPDATE", "USING"), verifier.UNDER, _using(lambda t: CREATE)),
]

DEFERRED = [
    ("M12", "drop the retention NOT EXISTS", "OVER_PERMISSIVE", "F4"),
    ("M13", "intersect purposes across issuers instead of union", "UNDER_PERMISSIVE", "F4"),
    ("M14", "retention maximum instead of minimum", "OVER_PERMISSIVE", "F4"),
]


@dataclass
class Result:
    id: str
    description: str
    expected: str
    observed: str
    detected: bool
    solver_ms: int | None
    detail: str


def run_compiler_mutation(conn, m: CompilerMutation) -> Result:
    def render(table, category):
        specs = install.policy_specs(table, category)
        if table != TABLE:
            return specs
        return [m.mutate(s) if s.name == m.policy else s for s in specs]

    with conn.transaction(force_rollback=True):
        for name, in conn.execute("SELECT polname FROM pg_policy WHERE polrelid = %s::regclass",
                                  (ROW,)).fetchall():
            conn.execute(f'DROP POLICY "{name}" ON {ROW}')
        for spec in render(TABLE, CATEGORY):
            conn.execute(spec.ddl())
        report = verifier.verify_table(conn, TABLE)
    target = next(c for c in report.clauses if (c.role, c.command, c.clause) == m.clause)
    others = [c for c in report.clauses if c is not target and c.outcome != verifier.FAITHFUL]
    witness = (target.counterexample or {})
    side = witness.get("over") or witness.get("under")
    detail = side["explanation"] if side else (target.reason or "")
    if others:
        detail += "; other clauses not FAITHFUL: " + ", ".join(
            f"{c.command} {c.clause} {c.outcome}" for c in others)
    return Result(m.id, m.description, m.expected, target.outcome,
                  target.outcome == m.expected, target.solver_ms, detail)


# ---------------------------------------------------------------- artefact mutations

def _vector(vector_id: str) -> dict:
    root = Path(__file__).resolve().parents[3]
    with open(root / "tests" / "vectors" / "signing" / "vectors.json", encoding="utf-8") as f:
        data = json.load(f)
    return data, next(v for v in data["vectors"] if v["id"] == vector_id)


def _time(value):
    return datetime.fromisoformat(value) if value else None


def _verify_vector(vector_id: str) -> str:
    from adce.ingest import signing

    data, vector = _vector(vector_id)
    registry = data["registry"]
    keys = [signing.CmKey(c["cm_id"], c["sig_alg"], c["public_key_pem"],
                          _time(c["key_valid_from"]), _time(c["key_valid_to"]))
            for c in registry["consent_managers"]]
    reg = signing.InMemoryRegistry(keys, registry["artefact_issuers"],
                                   registry["purposes"], registry["categories"])
    try:
        signing.verify(vector["raw"], reg)
        return "VERIFIES"
    except signing.Rejected as rejected:
        return f"{rejected.code} at step {rejected.step}"


def _db_refuses(conn, statements: list[str]) -> str:
    try:
        with conn.transaction(force_rollback=True):
            for statement in statements:
                conn.execute(statement)
        return "accepted"
    except psycopg.Error as exc:
        return f"refused: {type(exc).__name__}"


def _a3_empty_purposes(conn) -> str:
    # The generic policy is proven FAITHFUL for every artefact, so it covers
    # one with no purposes; shown here on the database too. Inside one
    # transaction that rolls back, as the owner: remove every purpose of an
    # ACTIVE artefact that has rows, then count, as adce_app, the rows of its
    # lineage visible under each registered purpose.
    with psycopg.connect(config.superuser_dsn()) as su, su.transaction(force_rollback=True):
        lineage, artefact, rows = su.execute(
            "SELECT a.lineage_id, a.artefact_id, count(t.*) FROM consent.consent_artefact a"
            " JOIN app.txn t ON t.lineage_id = a.lineage_id WHERE a.status = 'ACTIVE'"
            " GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 1").fetchone()
        purposes = [r[0] for r in su.execute("SELECT purpose_code FROM consent.purpose")]
        su.execute("DELETE FROM consent.artefact_purpose WHERE artefact_id = %s", (artefact,))
        su.execute("SET LOCAL ROLE adce_app")
        seen = 0
        for purpose in purposes:
            su.execute(f"SET LOCAL app.purpose = '{purpose}'")
            seen += su.execute("SELECT count(*) FROM app.txn WHERE lineage_id = %s",
                               (lineage,)).fetchone()[0]
    return f"0 of {rows} rows visible under every purpose" if seen == 0 else f"{seen} rows visible"


def artefact_results(conn) -> list[Result]:
    a5 = _db_refuses(conn, [
        ("INSERT INTO consent.consent_artefact (artefact_id, principal_id, fiduciary_id, cm_id,"
        " consent_start, consent_expiry, data_life_days, lineage_id, source_doc_id, content_digest)"
        " SELECT gen_random_uuid(), principal_id, fiduciary_id, cm_id, consent_start, consent_expiry,"
        " data_life_days, gen_random_uuid(), 'mutation-A5', repeat('0', 64)"
        " FROM consent.consent_artefact LIMIT 1")])
    a6 = _db_refuses(conn, [
        ("INSERT INTO consent.consent_artefact (artefact_id, principal_id, fiduciary_id, cm_id,"
        " consent_start, consent_expiry, data_life_days, status, supersedes_id, source_doc_id,"
        " content_digest)"
        " SELECT gen_random_uuid(), principal_id, fiduciary_id, cm_id, consent_start, consent_expiry,"
        " data_life_days, 'ACTIVE', artefact_id, 'mutation-A6', repeat('0', 64)"
        " FROM consent.consent_artefact WHERE status = 'ACTIVE' LIMIT 1")])
    a4_db = _db_refuses(conn, [
        ("UPDATE consent.consent_artefact SET consent_expiry = consent_start"
        " WHERE artefact_id = (SELECT artefact_id FROM consent.consent_artefact LIMIT 1)")])
    rows = [
        ("A1", "add a purpose never granted (V4)", "SIGNATURE_INVALID at step 6", _verify_vector("V4")),
        ("A2", "extend expiry past the signed value (V6b)", "SIGNATURE_INVALID at step 6",
         _verify_vector("V6b")),
        ("A3", "artefact whose purpose set is empty", "0 rows visible under every purpose",
         _a3_empty_purposes(conn)),
        ("A4", "consent_expiry <= consent_start (V26, and the database CHECK)",
         "SCHEMA_INVALID at step 3; database refuses",
         f"{_verify_vector('V26')}; database {a4_db}"),
        ("A5", "lineage_id not its own and no supersedes", "database refuses", f"database {a5}"),
        ("A6", "two ACTIVE artefacts in one lineage, inserted directly", "database refuses",
         f"database {a6}"),
    ]
    results = []
    for rid, desc, expected, observed in rows:
        if rid == "A3":
            ok = observed.startswith("0 of")
        elif rid == "A4":
            ok = observed.startswith("SCHEMA_INVALID at step 3") and "refused" in observed
        elif rid in ("A5", "A6"):
            ok = "refused" in observed
        else:
            ok = observed == expected
        results.append(Result(rid, desc, expected, observed, ok, None, ""))
    return results


def run_all(conn) -> list[Result]:
    return [run_compiler_mutation(conn, m) for m in COMPILER] + artefact_results(conn)


def table(results: list[Result]) -> str:
    lines = ["| Mutation | What changes | Expected | Observed | Detected | Solver ms | Counterexample or detail |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r.id} | {r.description} | {r.expected} | {r.observed} | "
                     f"{'yes' if r.detected else '**no**'} | {'' if r.solver_ms is None else r.solver_ms} | "
                     f"{r.detail} |")
    for rid, desc, expected, feature in DEFERRED:
        lines.append(f"| {rid} | {desc} | {expected} | deferred to Tier 3 ({feature} not built) | n/a | | |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the verifier's mutation tests.")
    parser.add_argument("--report", action="store_true", help="write bench/evidence/ files")
    args = parser.parse_args(argv)
    with psycopg.connect(config.owner_dsn()) as conn:
        results = run_all(conn)
    implemented = len(results)
    detected = sum(r.detected for r in results)
    heading = (f"17 compiler mutations plus 6 artefact mutations, of which {implemented} implemented"
               f" ({len(COMPILER)} compiler, {implemented - len(COMPILER)} artefact) and"
               f" {len(DEFERRED)} deferred to Tier 3. Detected: {detected} of {implemented}."
               f" Solver: {verifier.solver_version()}.")
    text = heading + "\n\n" + table(results)
    print(text)
    if args.report:
        out = Path(__file__).resolve().parents[3] / "bench" / "evidence"
        out.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y-%m-%d")
        (out / f"{stamp}_mutations.md").write_text(
            "# Mutation results\n\nCommand: `python -m adce.verifier.mutate --report`.\n\n"
            + text + "\n", encoding="utf-8")
        (out / f"{stamp}_mutations.json").write_text(json.dumps(
            [r.__dict__ for r in results], indent=2), encoding="utf-8")
    return 0 if detected == implemented else 1


if __name__ == "__main__":
    sys.exit(main())
