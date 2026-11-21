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

CAT = "BANK_TRANSACTIONS"


def test_every_condition_renders():
    for condition in Condition:
        assert conjunct_sql(condition, "app.txn", CAT)


def test_every_condition_is_a_conjunct_of_some_command():
    assert {c.condition for c in CONJUNCTS} == set(Condition)
    assert all(c.commands and c.commands <= ALL_COMMANDS for c in CONJUNCTS)


def test_rows_are_matched_by_lineage_not_by_artefact():
    rendered = conjunct_sql(Condition.LINEAGE, "app.txn", CAT)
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
    assert authorises_read_sql("app.txn", CAT) == authorised_sql("app.txn", CAT, READ_CONDITIONS)
    assert authorises_create_sql("app.txn", CAT) == authorised_sql("app.txn", CAT, CREATE_CONDITIONS)
    assert "a.artefact_id = app.txn.artefact_id" in authorises_create_sql("app.txn", CAT)
    assert "a.artefact_id = app.txn.artefact_id" not in authorises_read_sql("app.txn", CAT)


def test_predicate_renders_every_condition_once():
    rendered = authorises_create_sql("app.txn", CAT)
    for condition in CREATE_CONDITIONS:
        assert rendered.count(f"({conjunct_sql(condition, 'app.txn', CAT)})") == 1


def test_purpose_free_rendering_has_no_purpose_reference():
    without = tuple(c for c in READ_CONDITIONS if c is not Condition.PURPOSE_IN_SET)
    rendered = authorised_sql("app.txn", CAT, without)
    assert DECLARED_PURPOSE not in rendered
    assert "artefact_purpose" not in rendered


def test_unknown_command_is_rejected():
    with pytest.raises(ValueError):
        conditions_for("TRUNCATE")


def test_erasable_is_the_negated_purpose_free_read_predicate():
    from adce.compiler.semantics import ERASE_CONDITIONS, erasable_sql

    assert ERASE_CONDITIONS == tuple(
        c for c in READ_CONDITIONS if c not in (Condition.PURPOSE_IN_SET, Condition.WITHIN_STALE_BOUND))
    assert erasable_sql("app.txn", CAT) == "NOT " + authorised_sql("app.txn", CAT, ERASE_CONDITIONS)
    assert DECLARED_PURPOSE not in erasable_sql("app.txn", CAT)
    # The erasure role's rows are those no purpose can read, whatever the age of its transaction (F1).
    assert "transaction_timestamp" not in erasable_sql("app.txn", CAT)


def test_the_stale_bound_is_a_session_condition_outside_the_exists_and_first():
    from adce.compiler.semantics import (
        STALE_BOUND_SETTING,
        STALE_DEFAULT_SECONDS,
        authorises_read_sql,
    )

    for command in ALL_COMMANDS:
        assert Condition.WITHIN_STALE_BOUND in conditions_for(command)
    rendered = conjunct_sql(Condition.WITHIN_STALE_BOUND, "app.txn", CAT)
    assert STALE_BOUND_SETTING in rendered and str(STALE_DEFAULT_SECONDS) in rendered
    assert "clock_timestamp() - transaction_timestamp() <" in rendered     # strict: a zero bound admits nothing
    read = authorises_read_sql("app.txn", CAT)
    assert read.startswith(f"({rendered}) AND EXISTS (")                   # first, and outside the lookup
    assert rendered not in read.split(" AND EXISTS (", 1)[1]               # and not repeated inside it


def test_category_condition_applies_to_every_command():
    for command in ALL_COMMANDS:
        assert Condition.CATEGORY_COVERED in conditions_for(command)


def test_category_condition_is_a_runtime_lookup_with_a_literal_category():
    rendered = conjunct_sql(Condition.CATEGORY_COVERED, "app.loan_application", "LOAN_DETAILS")
    assert "consent.artefact_category" in rendered
    assert "ac.artefact_id = a.artefact_id" in rendered
    assert "ac.category_code = 'LOAN_DETAILS'" in rendered


def test_erasable_inherits_the_category_condition():
    from adce.compiler.semantics import ERASE_CONDITIONS

    assert Condition.CATEGORY_COVERED in ERASE_CONDITIONS


@pytest.mark.parametrize("category", ["", "loan_details", "X'; DROP TABLE app.txn; --", "A" * 65])
def test_only_well_formed_category_codes_are_rendered(category):
    with pytest.raises(ValueError):
        authorises_read_sql("app.txn", category)


def test_time_is_read_at_evaluation_not_at_transaction_start():
    # DECISIONS.md D7, FIXES.md item 6. now() is the transaction's start time.
    for rendered in (authorises_read_sql("app.txn", CAT), authorises_create_sql("app.txn", CAT)):
        assert "clock_timestamp()" in rendered
        assert "now()" not in rendered
