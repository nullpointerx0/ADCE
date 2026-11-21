"""The encoder's meaning for the staleness bound's SQL (F1): NULLIF, COALESCE, a text cast, an error."""

import z3

from adce.verifier import encode, sqlexpr

COLUMNS = {
    "consent_artefact": {"artefact_id": ("uuid", False)},
    "artefact_purpose": {"artefact_id": ("uuid", False)},
    "artefact_category": {"artefact_id": ("uuid", False)},
    "txn": {"txn_id": ("bigint", False)},
}
BOUND = ("(clock_timestamp() - transaction_timestamp()) < make_interval(secs => COALESCE("
         "(NULLIF(current_setting('app.max_stale_seconds'::text, true), ''::text))::integer, 5)::double precision)")


def _world():
    return encode.World("txn", COLUMNS)


def _admits(setting: str | None, age: int) -> bool:
    world = _world()
    true, _ = encode.encode(sqlexpr.parse(BOUND), world)
    value = world.setting("app.max_stale_seconds")
    constraints = [world.t - world.t_tx == age]
    if setting is None:
        constraints.append(value.null)
    else:
        constraints += [z3.Not(value.null), value.expr == z3.StringVal(setting)]
    solver = z3.Solver()
    solver.add(*constraints, true)
    return solver.check() == z3.sat


def test_unset_or_empty_takes_the_default_of_five_seconds():
    for setting in (None, ""):
        assert _admits(setting, 4) and not _admits(setting, 5)


def test_a_declared_bound_replaces_the_default():
    assert _admits("30", 29) and not _admits("30", 30)
    assert not _admits("1", 1)


def test_zero_admits_nothing():
    assert not _admits("0", 0)


def test_a_value_that_is_not_a_small_integer_raises_so_admits_nothing_never_the_default():
    for setting in ("abc", "1.5", "-1", "99999999999", "1 hour"):
        assert not _admits(setting, 0), setting


def test_a_cast_that_cannot_raise_adds_no_error_condition():
    world = _world()
    encode.encode(sqlexpr.parse("1 < 2"), world)
    encoder = encode._Encoder(world)
    encoder.boolean(sqlexpr.parse("1 < 2"), {})
    assert encoder.errors == []
