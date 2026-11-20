"""SMT encoders for ``semantics.ASSUMPTIONS`` (POLICY_COMPILER.md section 5).

Each assumption is a property every database state has, because a named
constraint or index enforces it. The proof may use it only while that object
exists: ``check_enforced`` reads the catalog before every proof, and a
missing object refuses the proof rather than letting it rely on a state the
database can leave.

Every entry in ``semantics.ASSUMPTIONS`` must have an encoder here, keyed by
its ``enforced_by`` name; ``encoders_for`` raises for one that does not, and a
test runs it over the whole tuple, so an assumption added without an encoder
fails the build. An encoder may return no formula only when it states why
the proof does not need the property (it then holds over a superset of the
database's states, which is the stronger result).
"""

from dataclasses import dataclass

import z3

from adce.compiler import semantics
from adce.verifier.encode import World

# 10000-01-01T00:00:00Z in seconds since the epoch: migration 015's bound.
TIMESTAMP_BOUND = 253402300800
CODE = z3.Plus(z3.Union([z3.Range("A", "Z"), z3.Re("_")]))


@dataclass(frozen=True)
class Encoded:
    formulas: tuple
    note: str = ""


def _forall_artefacts(world: World, body):
    a = z3.Const("assume.a", world.sorts["consent_artefact"])
    art = lambda column: world.field("consent_artefact", column)[0](a)
    return z3.ForAll([a], body(art))


def _expiry_after_start(world, category):
    return Encoded((_forall_artefacts(world, lambda f: f("consent_expiry") > f("consent_start")),))


def _life_positive(world, category):
    return Encoded((_forall_artefacts(world, lambda f: f("data_life_days") > 0),))


def _life_at_most(world, category):
    return Encoded((_forall_artefacts(world, lambda f: f("data_life_days") <= 36500),))


def _window_finite(world, category):
    return Encoded((), "times are integers in the encoding, so every one is finite by construction")


def _collected_at_range(world, category):
    return Encoded((world.row("collected_at").expr < TIMESTAMP_BOUND,))


def _set_cap(world, category):
    return Encoded((), "the predicates only ask whether a set contains one code, which no "
                       "bound on the set's size can change; the proof holds for sets of any size")


def _code_format(table: str, column: str):
    def encode(world, category):
        sort = world.sorts[table]
        x = z3.Const(f"assume.{table}", sort)
        code = world.field(table, column)[0](x)
        formulas = [z3.ForAll([x], z3.And(z3.InRe(code, CODE), z3.Length(code) <= 64))]
        return Encoded(tuple(formulas))
    return encode


def _one_active_per_lineage(world, category):
    sort = world.sorts["consent_artefact"]
    a1, a2 = z3.Const("assume.a1", sort), z3.Const("assume.a2", sort)
    status = world.field("consent_artefact", "status")[0]
    lineage = world.field("consent_artefact", "lineage_id")[0]
    active = world.status["ACTIVE"]
    return Encoded((z3.ForAll([a1, a2], z3.Implies(
        z3.And(status(a1) == active, status(a2) == active, lineage(a1) == lineage(a2)),
        a1 == a2)),))


ENCODERS = {
    "consent_artefact_check": _expiry_after_start,
    "consent_artefact_data_life_days_check": _life_positive,
    "consent_artefact_data_life_days_max": _life_at_most,
    "consent_artefact_window_finite": _window_finite,
    "collected_at_range": _collected_at_range,
    "artefact_purpose_at_most_32": _set_cap,
    "artefact_category_at_most_16": _set_cap,
    "purpose_code_format": _code_format("artefact_purpose", "purpose_code"),
    "data_category_code_format": _code_format("artefact_category", "category_code"),
    "consent_artefact_one_active_per_lineage": _one_active_per_lineage,
}


class MissingEncoder(RuntimeError):
    pass


class AssumptionNotEnforced(RuntimeError):
    """A schema object an assumption rests on is missing from the database."""


def encoders_for(assumptions=semantics.ASSUMPTIONS):
    missing = [a.enforced_by for a in assumptions if a.enforced_by not in ENCODERS]
    if missing:
        raise MissingEncoder(f"assumptions with no SMT encoder: {missing}")
    return [(a, ENCODERS[a.enforced_by]) for a in assumptions]


def encode_all(world: World, category: str, assumptions=semantics.ASSUMPTIONS) -> list:
    formulas = []
    for _, encoder in encoders_for(assumptions):
        formulas.extend(encoder(world, category).formulas)
    return formulas


ENFORCING_OBJECTS = """
SELECT conname FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace
WHERE n.nspname IN ('consent', 'app')
UNION SELECT tgname FROM pg_trigger WHERE NOT tgisinternal
UNION SELECT indexname FROM pg_indexes WHERE schemaname IN ('consent', 'app')
"""


def check_enforced(conn, table: str, assumptions=semantics.ASSUMPTIONS) -> None:
    """Refuse the proof if any assumption's enforcing object is missing."""
    present = {r[0] for r in conn.execute(ENFORCING_OBJECTS).fetchall()}
    missing = []
    for a in assumptions:
        name = f"{table}_{a.enforced_by}" if a.per_governed_table else a.enforced_by
        if name not in present:
            missing.append(name)
    if missing:
        raise AssumptionNotEnforced(
            "refusing the proof: assumptions rest on schema objects that do not exist: "
            + ", ".join(missing))
