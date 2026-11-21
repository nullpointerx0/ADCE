"""What an artefact authorises, stated directly in SMT (POLICY_COMPILER.md section 2).

This is A, the authoritative side of the faithfulness proof. It is written
here, from the specification's prose, and deliberately does not import
``adce.compiler.semantics``: the installed policies are rendered from that
module, and a proof that compared the module with itself would be circular
(gate decision of 2026-11-20). P, the other side, is parsed from the policy
text PostgreSQL stores.

In the notation of POLICY_COMPILER.md section 5, a row ``r`` of a governed
table in data category ``cat`` is authorised under artefact ``a``, declared
purpose ``p`` and time ``t`` when:

1. ``lineage(a) = r.lineage``
2. ``status(a) = ACTIVE``
3. ``start(a) <= t < expiry(a)``
4. ``p`` is declared and ``covers_purpose(a, p)``
5. ``r.collected + life(a) * day > t``
6. ``covers_cat(a, cat)``

and may be created under ``a`` when also

7. ``id(a) = r.artefact``.

A session (the read and create properties, not erasure) must also be within its staleness bound, F1:

8. ``t - t_begin < bound``, where ``bound`` is the integer in the session's ``app.max_stale_seconds``
   if it is set and not empty, 5 if it is unset or empty. A value that is not a non-negative integer
   within 32 bits raises in PostgreSQL, so admits nothing; zero admits nothing.

A row is erasable when no artefact satisfies conditions 1, 2, 3, 5 and 6.
"""

import z3

from adce.verifier.encode import World

DAY = 86400
STALE_SETTING = "app.max_stale_seconds"
STALE_DEFAULT = 5   # deliberately written here and not imported from the compiler (see the module docstring)
INT4_MAX = 2147483647


def _stale_ok(world: World):                                                       # 8
    declared = world.setting(STALE_SETTING)
    unset = z3.Or(declared.null, declared.expr == z3.StringVal(""))
    n = z3.StrToInt(declared.expr)
    age = world.t - world.t_tx
    return z3.Or(z3.And(unset, age < STALE_DEFAULT),
                 z3.And(z3.Not(unset), n >= 0, n <= INT4_MAX, age < n))


def _artefact(world: World, name: str):
    return z3.Const(name, world.sorts["consent_artefact"])


def _conditions(world: World, a, category: str, *, purpose: bool, evidence: bool):
    art = lambda column: world.field("consent_artefact", column)[0](a)
    conds = [
        art("lineage_id") == world.row("lineage_id").expr,                        # 1
        art("status") == world.status["ACTIVE"],                                   # 2
        art("consent_start") <= world.t, world.t < art("consent_expiry"),          # 3
        world.row("collected_at").expr + art("data_life_days") * DAY > world.t,    # 5
    ]
    ac = z3.Const("spec.ac", world.sorts["artefact_category"])
    ac_field = lambda column: world.field("artefact_category", column)[0](ac)
    conds.append(z3.Exists([ac], z3.And(ac_field("artefact_id") == art("artefact_id"),   # 6
                                        ac_field("category_code") == z3.StringVal(category))))
    if purpose:
        ap = z3.Const("spec.ap", world.sorts["artefact_purpose"])
        ap_field = lambda column: world.field("artefact_purpose", column)[0](ap)
        conds.append(z3.Not(world.purpose_null))                                    # 4
        conds.append(z3.Exists([ap], z3.And(ap_field("artefact_id") == art("artefact_id"),
                                            ap_field("purpose_code") == world.purpose)))
    if evidence:
        conds.append(art("artefact_id") == world.row("artefact_id").expr)          # 7
    if purpose:
        conds.append(_stale_ok(world))                                             # 8
    return conds


def authorises_read(world: World, category: str) -> z3.BoolRef:
    a = _artefact(world, "spec.a")
    return z3.Exists([a], z3.And(*_conditions(world, a, category, purpose=True, evidence=False)))


def authorises_create(world: World, category: str) -> z3.BoolRef:
    a = _artefact(world, "spec.a")
    return z3.Exists([a], z3.And(*_conditions(world, a, category, purpose=True, evidence=True)))


def erasable(world: World, category: str) -> z3.BoolRef:
    a = _artefact(world, "spec.a")
    return z3.Not(z3.Exists([a], z3.And(*_conditions(world, a, category, purpose=False,
                                                      evidence=False))))


PROPERTIES = {"read": authorises_read, "create": authorises_create, "erasable": erasable}
