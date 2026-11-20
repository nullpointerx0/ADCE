"""The verifier's parts, without a database (POLICY_COMPILER.md sections 3 and 5).

The columns below are the catalog's description of the tables a policy on
``app.txn`` reads; tests/integration/test_verifier.py runs the same code on
the live catalog and the policies PostgreSQL actually stores.
"""

import pytest
import z3

from adce.compiler import semantics
from adce.compiler.semantics import Assumption
from adce.verifier import assumptions, encode, sqlexpr
from adce.verifier import verify as verifier

TS = "timestamp with time zone"
COLUMNS = {
    "consent_artefact": {
        "artefact_id": ("uuid", False), "lineage_id": ("uuid", False),
        "status": ("USER-DEFINED", False), "consent_start": (TS, False),
        "consent_expiry": (TS, False), "data_life_days": ("integer", False),
        "supersedes_id": ("uuid", True),
    },
    "artefact_purpose": {"artefact_id": ("uuid", False), "purpose_code": ("text", False)},
    "artefact_category": {"artefact_id": ("uuid", False), "category_code": ("text", False)},
    "txn": {
        "txn_id": ("bigint", False), "account_id": ("bigint", False), "amount": ("numeric", False),
        "txn_time": (TS, False), "merchant_category": ("text", False),
        "artefact_id": ("uuid", False), "collected_at": (TS, False), "lineage_id": ("uuid", False),
    },
}
CATEGORY = "BANK_TRANSACTIONS"
READ = semantics.authorises_read_sql("app.txn", CATEGORY)
CREATE = semantics.authorises_create_sql("app.txn", CATEGORY)
ERASABLE = semantics.erasable_sql("app.txn", CATEGORY)

# As pg_get_expr prints a policy: casts, extra parentheses, the join wrapped.
STORED = (
    "(EXISTS ( SELECT 1\n   FROM (consent.consent_artefact a\n"
    "     JOIN consent.artefact_purpose ap ON ((ap.artefact_id = a.artefact_id)))\n"
    "  WHERE ((a.lineage_id = txn.lineage_id) AND (a.status = 'ACTIVE'::consent.artefact_status)"
    " AND ((clock_timestamp() >= a.consent_start) AND (clock_timestamp() < a.consent_expiry))"
    " AND (ap.purpose_code = current_setting('app.purpose'::text, true))"
    " AND ((txn.collected_at + make_interval(days => a.data_life_days)) > clock_timestamp())"
    " AND (EXISTS ( SELECT 1\n           FROM consent.artefact_category ac\n"
    "          WHERE ((ac.artefact_id = a.artefact_id)"
    " AND (ac.category_code = 'BANK_TRANSACTIONS'::text)))))))"
)


def policy(name, command, using=None, check=None, roles=("adce_app",), permissive=True):
    return verifier.Policy(name, command, permissive, using, check, list(roles))


def verdict(clause, policies, **kwargs):
    role, command, which = clause
    return verifier.verify_clause(COLUMNS, "txn", CATEGORY, role, command, which, policies, **kwargs)


SELECT = ("adce_app", "SELECT", "USING")


# ---------------------------------------------------------------- parser

def test_parser_reads_the_form_postgresql_stores():
    tree = sqlexpr.parse(STORED)
    assert isinstance(tree, sqlexpr.Exists)
    assert isinstance(tree.source, sqlexpr.Join)
    assert tree.source.right == sqlexpr.Table("consent", "artefact_purpose", "ap")
    conjuncts = tree.where.args
    assert conjuncts[1] == sqlexpr.Binary(
        "=", sqlexpr.Column("a", "status"), sqlexpr.Literal("ACTIVE", "consent.artefact_status"))
    data_life = conjuncts[4].left.right
    assert data_life == sqlexpr.Call("make_interval", (),
                                     (("days", sqlexpr.Column("a", "data_life_days")),))


def test_parser_reads_the_renderers_own_text():
    for text in (READ, CREATE, ERASABLE):
        sqlexpr.parse(text)


@pytest.mark.parametrize("text", [
    "(SELECT 1)",  # scalar subquery
    "txn.amount > 0 txn.amount",  # trailing input
    "txn.amount ~ 'x'",  # unknown operator
    "EXISTS (SELECT 2 FROM consent.consent_artefact a)",
])
def test_parser_refuses_text_outside_the_grammar(text):
    with pytest.raises(sqlexpr.ParseError):
        sqlexpr.parse(text)


def test_multiword_casts_and_named_arguments():
    tree = sqlexpr.parse("(txn.collected_at)::timestamp with time zone > make_interval(hours => 1)")
    assert tree.left == sqlexpr.Cast(sqlexpr.Column("txn", "collected_at"), "timestamp with time zone")


# ---------------------------------------------------------------- encoder

def test_unqualified_column_resolves_to_the_only_table_that_has_it():
    # PostgreSQL prints a top-level column unqualified (mutation M6 found this).
    result = verdict(SELECT, [policy("p", "SELECT", using=f"({READ}) AND (amount > (0)::numeric)")])
    assert result.outcome == verifier.UNDER


def test_an_ambiguous_unqualified_column_is_refused_not_guessed():
    text = "EXISTS (SELECT 1 FROM consent.consent_artefact a WHERE lineage_id = txn.lineage_id)"
    result = verdict(SELECT, [policy("p", "SELECT", using=text)])
    assert result.outcome == verifier.UNKNOWN
    assert "unqualified column 'lineage_id'" in result.reason


def test_an_undeclared_purpose_compares_as_null_in_three_valued_logic():
    world = encode.World("txn", COLUMNS)
    t, f = encode.encode(sqlexpr.parse("NOT (current_setting('app.purpose', true) = 'X')"), world)
    solver = z3.Solver()
    solver.add(world.purpose_null, z3.Or(t, f))
    assert solver.check() == z3.unsat  # neither TRUE nor FALSE: NULL


def test_unsupported_sql_is_unknown_never_a_pass():
    result = verdict(SELECT, [policy("p", "SELECT", using="txn.merchant_category LIKE 'G%'")])
    assert result.outcome == verifier.UNKNOWN


# ---------------------------------------------------------------- proofs

@pytest.mark.parametrize("clause, text", [
    (SELECT, READ),
    (("adce_app", "DELETE", "USING"), READ),
    (("adce_lifecycle", "SELECT", "USING"), ERASABLE),
])
def test_the_renderers_predicates_are_faithful(clause, text):
    result = verdict(clause, [policy("p", clause[1], using=text, roles=(clause[0],))])
    assert result.outcome == verifier.FAITHFUL, result


def test_the_create_predicate_is_faithful():
    result = verdict(("adce_app", "INSERT", "WITH CHECK"), [policy("p", "INSERT", check=CREATE)])
    assert result.outcome == verifier.FAITHFUL


def test_the_read_predicate_is_not_faithful_as_a_create_predicate():
    # Mutation M16 at unit level: read and create are proved separately.
    result = verdict(("adce_app", "INSERT", "WITH CHECK"), [policy("p", "INSERT", check=READ)])
    assert result.outcome == verifier.OVER


def test_now_is_not_the_evaluation_instant():
    # DECISIONS.md D7: now() is the transaction's start, so it reads past an expiry.
    text = READ.replace("clock_timestamp() < a.consent_expiry", "now() < a.consent_expiry")
    assert verdict(SELECT, [policy("p", "SELECT", using=text)]).outcome == verifier.OVER


def test_an_extra_permissive_policy_is_part_of_what_is_proven():
    policies = [policy("p", "SELECT", using=READ), policy("extra", "SELECT", using="true")]
    result = verdict(SELECT, policies)
    assert result.outcome == verifier.OVER
    assert sorted(result.policies) == ["extra", "p"]


def test_a_policy_for_public_applies_to_the_application_role():
    policies = [policy("p", "SELECT", using=READ), policy("extra", "ALL", using="true", roles=("public",))]
    assert verdict(SELECT, policies).outcome == verifier.OVER


def test_a_restrictive_policy_narrows_the_permissive_ones():
    policies = [policy("p", "SELECT", using=READ),
                policy("r", "SELECT", using="(txn.amount > (0)::numeric)", permissive=False)]
    assert verdict(SELECT, policies).outcome == verifier.UNDER


def test_no_policy_admits_nothing():
    assert verdict(SELECT, []).outcome == verifier.UNDER


def test_unknown_from_the_solver_is_not_a_pass():
    # A resource budget too small to finish: deterministic, unlike a timeout.
    result = verdict(SELECT, [policy("p", "SELECT", using=READ)], rlimit=1)
    assert result.outcome == verifier.UNKNOWN


def test_counterexample_is_a_readable_state_with_a_reproduction():
    text = READ.replace(" AND (a.status = 'ACTIVE')", "")
    result = verifier.verify_clause(COLUMNS, "txn", CATEGORY, *SELECT,
                                    [policy("p", "SELECT", using=text)], key_column="txn_id")
    state = result.counterexample["over"]
    assert result.outcome == verifier.OVER
    assert state["specification_admits_row"] is False
    assert any(a["status"] != "ACTIVE" for a in state["artefacts"])
    assert "ROLLBACK;" in state["repro_sql"] and "policy_admits_row" in state["repro_sql"]


# ---------------------------------------------------------------- assumptions

def test_every_proof_assumption_has_an_smt_encoder():
    assert len(assumptions.encoders_for()) == len(semantics.ASSUMPTIONS)


def test_an_assumption_without_an_encoder_fails_the_build():
    extra = (*semantics.ASSUMPTIONS, Assumption("something new", "no_such_constraint"))
    with pytest.raises(assumptions.MissingEncoder, match="no_such_constraint"):
        assumptions.encoders_for(extra)


def test_the_one_active_per_lineage_assumption_is_needed():
    # Without it the solver builds two ACTIVE artefacts in one lineage, one
    # covering the purpose and one not; the proof of the read predicate does
    # not need it, but the create predicate's equivalence is checked with it,
    # and the encoder must yield a real formula rather than nothing.
    world = encode.World("txn", COLUMNS)
    formulas = assumptions.ENCODERS["consent_artefact_one_active_per_lineage"](world, CATEGORY).formulas
    assert formulas and all(z3.is_quantifier(f) for f in formulas)
