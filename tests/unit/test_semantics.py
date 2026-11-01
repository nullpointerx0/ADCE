from adce.compiler.semantics import (
    CONDITIONS,
    DECLARED_PURPOSE,
    Condition,
    authorised_sql,
    conjunct_sql,
)


def test_every_condition_renders():
    for condition in Condition:
        assert conjunct_sql(condition, "app.txn")


def test_rows_are_matched_by_lineage_not_by_artefact():
    rendered = conjunct_sql(Condition.LINEAGE, "app.txn")
    assert "app.txn.lineage_id" in rendered
    assert "artefact_id" not in rendered


def test_predicate_renders_every_condition_once():
    rendered = authorised_sql("app.txn")
    for condition in CONDITIONS:
        assert rendered.count(f"({conjunct_sql(condition, 'app.txn')})") == 1


def test_purpose_free_rendering_has_no_purpose_reference():
    without = tuple(c for c in CONDITIONS if c is not Condition.PURPOSE_IN_SET)
    rendered = authorised_sql("app.txn", without)
    assert DECLARED_PURPOSE not in rendered
    assert "artefact_purpose" not in rendered
