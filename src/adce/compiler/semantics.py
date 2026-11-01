"""Authorisation semantics: the single source of every enforcement predicate.

POLICY_COMPILER.md section 2. A row ``r`` of a governed table is authorised
under declared purpose ``p`` at time ``t`` when some artefact ``a`` satisfies
every condition in ``CONDITIONS``. Every policy predicate installed in the
database is rendered from this module; no predicate text is written anywhere
else (enforced by tests/adversarial/test_policy_source.py).

Not yet here: condition 6 (category, FIXES.md item 5). The SMT encoding
arrives with the verifier; ``ASSUMPTIONS`` records what it must assume.
"""

from dataclasses import dataclass
from enum import Enum

# t: the instant every time-dependent condition is evaluated against.
NOW = "now()"

# p: the declared session purpose. NULL when never set and '' after a
# transaction-local setting has ended; neither equals any purpose code
# (consent.purpose forbids ''), so an undeclared purpose admits nothing.
DECLARED_PURPOSE = "current_setting('app.purpose', true)"


class Condition(Enum):
    LINEAGE = 1  # r.lineage_id = a.lineage_id (DECISIONS.md D4)
    STATUS_ACTIVE = 2  # a.status = ACTIVE
    WITHIN_WINDOW = 3  # a.consent_start <= t < a.consent_expiry
    PURPOSE_IN_SET = 4  # p in purposes(a)
    WITHIN_DATA_LIFE = 5  # r.collected_at + a.data_life_days > t


CONDITIONS: tuple[Condition, ...] = tuple(Condition)


def conjunct_sql(condition: Condition, row: str) -> str:
    """One condition as SQL. ``row`` qualifies the governed row's columns,
    ``a`` is the artefact and ``ap`` its purpose rows."""
    match condition:
        case Condition.LINEAGE:
            return f"a.lineage_id = {row}.lineage_id"
        case Condition.STATUS_ACTIVE:
            return "a.status = 'ACTIVE'"
        case Condition.WITHIN_WINDOW:
            return f"{NOW} >= a.consent_start AND {NOW} < a.consent_expiry"
        case Condition.PURPOSE_IN_SET:
            return f"ap.purpose_code = {DECLARED_PURPOSE}"
        case Condition.WITHIN_DATA_LIFE:
            return f"{row}.collected_at + make_interval(days => a.data_life_days) > {NOW}"
    raise ValueError(f"no SQL rendering for {condition}")


def authorised_sql(row: str, conditions: tuple[Condition, ...] = CONDITIONS) -> str:
    """``EXISTS`` over artefacts satisfying ``conditions`` for the row ``row``."""
    joins = ""
    if Condition.PURPOSE_IN_SET in conditions:
        joins = " JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id"
    where = " AND ".join(f"({conjunct_sql(c, row)})" for c in conditions)
    return f"EXISTS (SELECT 1 FROM consent.consent_artefact a{joins} WHERE {where})"


@dataclass(frozen=True)
class Assumption:
    """A property of every database state, which the faithfulness proof may
    assume because the database cannot contain a state violating it."""

    statement: str
    enforced_by: str  # name of the constraint or index that guarantees it


ASSUMPTIONS: tuple[Assumption, ...] = (
    Assumption("a.consent_expiry > a.consent_start", "consent_artefact_check"),
    Assumption("a.data_life_days > 0", "consent_artefact_data_life_days_check"),
    # Without this the solver can build two ACTIVE artefacts in one lineage and
    # report a spurious OVER_PERMISSIVE counterexample (FIXES.md item 1).
    Assumption(
        "at most one ACTIVE artefact per lineage_id",
        "consent_artefact_one_active_per_lineage",
    ),
)
