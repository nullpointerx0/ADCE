import pytest

from adce.compiler.semantics import (
    ALL_COMMANDS,
    CONJUNCTS,
    CREATE_CONDITIONS,
    DECLARED_PURPOSE,
    READ_CONDITIONS,
    Condition,
    authorised_sql,
    authorises_create_sql,
    authorises_read_sql,
    conditions_for,
    conjunct_sql,
)


def test_every_condition_renders():
    for condition in Condition:
        assert conjunct_sql(condition, "app.txn")


def test_every_condition_is_a_conjunct_of_some_command():
    assert {c.condition for c in CONJUNCTS} == set(Condition)
    assert all(c.commands and c.commands <= ALL_COMMANDS for c in CONJUNCTS)


def test_rows_are_matched_by_lineage_not_by_artefact():
    rendered = conjunct_sql(Condition.LINEAGE, "app.txn")
    assert "app.txn.lineage_id" in rendered
    assert "artefact_id" not in rendered


def test_create_is_read_plus_the_evidence_condition():
    assert Condition.EVIDENCE_IS_ACTIVE not in READ_CONDITIONS
    assert CREATE_CONDITIONS == READ_CONDITIONS + (Condition.EVIDENCE_IS_ACTIVE,)


@pytest.mark.parametrize("command", ["SELECT", "UPDATE", "DELETE"])
def test_reads_updates_and_deletes_use_the_read_predicate(command):
    # Mutation M17 would put the evidence condition here and block maintenance
    # of rows whose evidence artefact has since been superseded.
    assert conditions_for(command) == READ_CONDITIONS


def test_named_predicates_render_their_condition_sets():
    assert authorises_read_sql("app.txn") == authorised_sql("app.txn", READ_CONDITIONS)
    assert authorises_create_sql("app.txn") == authorised_sql("app.txn", CREATE_CONDITIONS)
    assert "a.artefact_id = app.txn.artefact_id" in authorises_create_sql("app.txn")
    assert "a.artefact_id = app.txn.artefact_id" not in authorises_read_sql("app.txn")


def test_predicate_renders_every_condition_once():
    rendered = authorises_create_sql("app.txn")
    for condition in CREATE_CONDITIONS:
        assert rendered.count(f"({conjunct_sql(condition, 'app.txn')})") == 1


def test_purpose_free_rendering_has_no_purpose_reference():
    without = tuple(c for c in READ_CONDITIONS if c is not Condition.PURPOSE_IN_SET)
    rendered = authorised_sql("app.txn", without)
    assert DECLARED_PURPOSE not in rendered
    assert "artefact_purpose" not in rendered


def test_unknown_command_is_rejected():
    with pytest.raises(ValueError):
        conditions_for("TRUNCATE")


def test_erasable_is_the_negated_purpose_free_read_predicate():
    from adce.compiler.semantics import ERASE_CONDITIONS, erasable_sql

    assert ERASE_CONDITIONS == tuple(c for c in READ_CONDITIONS if c is not Condition.PURPOSE_IN_SET)
    assert erasable_sql("app.txn") == "NOT " + authorised_sql("app.txn", ERASE_CONDITIONS)
    assert DECLARED_PURPOSE not in erasable_sql("app.txn")
