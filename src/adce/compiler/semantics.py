# Flow: enforcement; the installer turns these rules into row-level policies.
# Reads: consent artefact, purpose and category tables when PostgreSQL runs the SQL.
# Writes: this module only builds SQL strings; it does not change the database.
# Security: rows need matching consent, purpose, category and time conditions.
# Demo: Loan service, Marketing dashboard and The verifier.
"""Authorisation semantics: the single source of every enforcement predicate.

POLICY_COMPILER.md sections 1 and 2. Two properties, each a predicate over a
governed row ``r``, an artefact ``a``, the declared purpose ``p`` and time ``t``:

- ``authorises_read``: ``r`` may be seen, updated or deleted. The conditions
  of POLICY_COMPILER section 2.
- ``authorises_create``: ``r`` may be inserted. ``authorises_read`` and also
  ``r.artefact_id`` is the lineage's ACTIVE artefact, so a new row's evidence
  tag names the artefact that authorised collecting it.

and one derived from them for the lifecycle role (DECISIONS.md D1):

- ``erasable``: no purpose can read ``r``. The negation of ``authorises_read``
  with the purpose condition removed, since the lifecycle role erases what no
  purpose may see and has no purpose of its own.

Each conjunct names the commands it applies to; a predicate is the conjunction
of the conjuncts for its command. Every installed policy is rendered from this
module and no predicate text is written anywhere else (enforced by
tests/adversarial/test_policy_source.py).

Every predicate is rendered for one governed table, whose data category
(``consent.table_category``, DECISIONS.md D2) is fixed when the policy is
compiled. The artefact's category set is not, so condition 6 is a runtime
lookup with the table's category as a literal.

The SMT encoding arrives with the verifier; ``ASSUMPTIONS`` records what it
must assume.
"""

import re
from dataclasses import dataclass
from enum import Enum

# t: the instant every time-dependent condition is evaluated against. The
# time of evaluation, not now(), which is the time the transaction began and
# would let a long transaction keep reading past an expiry (DECISIONS.md D7).
# clock_timestamp() is volatile, so the planner cannot fold it to a constant.
# This does not address D2: a REPEATABLE READ snapshot taken before a
# withdrawal still shows the artefact as ACTIVE, whatever the clock says.
NOW = "clock_timestamp()"

# F1 (FEATURES_V2.md), mechanism 1: a session may read governed rows only while its transaction is
# younger than a bound. The snapshot of an older REPEATABLE READ transaction may predate a
# withdrawal, and the policy's own lookup of the artefact is served from that snapshot, so the
# predicate cannot see the withdrawal; it can refuse to serve from a snapshot that has grown too old.
# The bound is declared per session in app.max_stale_seconds, like the purpose, and is 5 seconds when
# the setting is unset or empty (what a pooled connection holds after a transaction-local SET ended).
# Zero or a negative bound admits nothing, and a value that is not an integer raises, so no
# malformed value reads more. A session can raise its own bound: the fence worker (mechanism 2) is
# the bound that does not depend on the session. The age is clock_timestamp() minus
# transaction_timestamp(), at each evaluation, as for every time in this module (DECISIONS.md D7).
STALE_BOUND_SETTING = "app.max_stale_seconds"
STALE_DEFAULT_SECONDS = 5

# p: the declared session purpose. NULL when never set and '' after a
# transaction-local setting has ended; neither equals any purpose code
# (consent.purpose forbids ''), so an undeclared purpose admits nothing.
DECLARED_PURPOSE = "current_setting('app.purpose', true)"

ALL_COMMANDS: frozenset[str] = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})

# A category code is rendered into policy text as a literal, so only codes of
# this shape are rendered at all.
CATEGORY_PATTERN = re.compile(r"[A-Z_]{1,64}")


class Condition(Enum):
    """Names each condition in a consent policy. It is an in-memory enum and does not access either
    database."""
    LINEAGE = 1  # r.lineage_id = a.lineage_id (DECISIONS.md D4)
    STATUS_ACTIVE = 2  # a.status = ACTIVE
    WITHIN_WINDOW = 3  # a.consent_start <= t < a.consent_expiry
    PURPOSE_IN_SET = 4  # p in purposes(a)
    WITHIN_DATA_LIFE = 5  # r.collected_at + a.data_life_days > t
    CATEGORY_COVERED = 6  # category(table of r) in categories(a) (DECISIONS.md D2)
    EVIDENCE_IS_ACTIVE = 7  # r.artefact_id = a.artefact_id (DECISIONS.md D1, 2026-11-01)
    WITHIN_STALE_BOUND = 8  # t - t_begin < the session's declared bound (F1); about the session, not the row


@dataclass(frozen=True)
class Conjunct:
    """Pairs a condition with the SQL commands that use it. It holds data in memory and makes no
    database changes."""
    condition: Condition
    commands: frozenset[str] = ALL_COMMANDS


CONJUNCTS: tuple[Conjunct, ...] = (
    Conjunct(Condition.WITHIN_STALE_BOUND),
    Conjunct(Condition.LINEAGE),
    Conjunct(Condition.STATUS_ACTIVE),
    Conjunct(Condition.WITHIN_WINDOW),
    Conjunct(Condition.PURPOSE_IN_SET),
    Conjunct(Condition.WITHIN_DATA_LIFE),
    Conjunct(Condition.CATEGORY_COVERED),
    # Insert only: rows collected under an artefact that was later superseded
    # legitimately keep naming it, and must stay maintainable (mutation M17).
    Conjunct(Condition.EVIDENCE_IS_ACTIVE, frozenset({"INSERT"})),
)


# Each SQL command gets only its own conditions; inserts have an extra evidence check.
def conditions_for(command: str) -> tuple[Condition, ...]:
    """Take a SQL command and return its required conditions. Raise ValueError for an unknown command.
    No database is accessed."""
    if command not in ALL_COMMANDS:
        raise ValueError(f"unknown command {command!r}")
    return tuple(c.condition for c in CONJUNCTS if command in c.commands)


READ_CONDITIONS = conditions_for("SELECT")
CREATE_CONDITIONS = conditions_for("INSERT")


def _category_literal(category: str) -> str:
    if not CATEGORY_PATTERN.fullmatch(category):
        raise ValueError(f"not a category code: {category!r}")
    return f"'{category}'"


def conjunct_sql(condition: Condition, row: str, category: str) -> str:
    """One condition as SQL. ``row`` qualifies the governed row's columns,
    ``category`` is its table's data category, ``a`` is the artefact and
    ``ap`` its purpose rows.

    Viva: Take a condition, row qualifier and category and return its SQL predicate. Raise
    ValueError for unsupported conditions or invalid categories. No database is accessed."""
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
        case Condition.CATEGORY_COVERED:
            return (
                "EXISTS (SELECT 1 FROM consent.artefact_category ac"
                " WHERE ac.artefact_id = a.artefact_id"
                f" AND ac.category_code = {_category_literal(category)})"
            )
        case Condition.WITHIN_STALE_BOUND:
            return (
                f"{NOW} - transaction_timestamp() < make_interval(secs => COALESCE("
                f"NULLIF(current_setting('{STALE_BOUND_SETTING}', true), '')::integer, "
                f"{STALE_DEFAULT_SECONDS})::double precision)"
            )
        case Condition.EVIDENCE_IS_ACTIVE:
            # With LINEAGE and STATUS_ACTIVE, a is the lineage's one ACTIVE artefact.
            return f"a.artefact_id = {row}.artefact_id"
    raise ValueError(f"no SQL rendering for {condition}")


# The database will look for a matching consent artefact for each governed row.
def authorised_sql(row: str, category: str, conditions: tuple[Condition, ...]) -> str:
    """``EXISTS`` over artefacts satisfying ``conditions`` for the row ``row``
    of a table in data category ``category``.

    Viva: Take a row qualifier, category and conditions and return a consent lookup predicate.
    Invalid categories can raise ValueError. The returned SQL reads consent when PostgreSQL
    evaluates it; this function writes nothing."""
    joins = ""
    if Condition.PURPOSE_IN_SET in conditions:
        joins = " JOIN consent.artefact_purpose ap ON ap.artefact_id = a.artefact_id"
    # The session condition reads nothing of the row or the artefact, so it stands outside the
    # EXISTS and, first in the AND, a session past its bound skips the per-row lookups.
    outer = [c for c in conditions if c is Condition.WITHIN_STALE_BOUND]
    inner = [c for c in conditions if c is not Condition.WITHIN_STALE_BOUND]
    where = " AND ".join(f"({conjunct_sql(c, row, category)})" for c in inner)
    found = f"EXISTS (SELECT 1 FROM consent.consent_artefact a{joins} WHERE {where})"
    if not outer:
        return found
    return " AND ".join(f"({conjunct_sql(c, row, category)})" for c in outer) + f" AND {found}"


# F5 (FEATURES_V2.md): the auditor's read predicate. The same six conditions as the application's, over the history
# of artefact state instead of its current state, at the instant the session declares in app.as_of (integer epoch
# seconds: the verifier models time as integers). Unset or empty, the instant is NULL and nothing is admitted; a
# value that is not an integer raises; an instant after the evaluation instant admits nothing (refused, not
# clamped to now). A version is valid at the instant when sys_from <= instant and sys_to is NULL or later.
# There is no as-of branch in the application's policies, so the setting is inert for adce_app.
AS_OF_SETTING = "app.as_of"
AS_OF = f"to_timestamp(NULLIF(current_setting('{AS_OF_SETTING}', true), '')::bigint)"


def _valid_at(alias: str) -> str:
    return f"{alias}.sys_from <= {AS_OF} AND ({alias}.sys_to IS NULL OR {AS_OF} < {alias}.sys_to)"


def authorises_read_as_of_sql(row: str, category: str) -> str:
    """The read predicate evaluated as of ``app.as_of``, over the history tables (role adce_auditor, SELECT only).

    Viva: Build the auditor read predicate for a row and category at the declared time. Return SQL;
    raise ValueError for an invalid category. This function does not query or change a database."""
    cat = _category_literal(category)
    return (
        f"{AS_OF} <= {NOW} AND EXISTS (SELECT 1 FROM consent.consent_artefact_history a"
        " JOIN consent.artefact_purpose_history ap ON ap.artefact_id = a.artefact_id"
        f" WHERE (a.lineage_id = {row}.lineage_id) AND ({_valid_at('a')}) AND (a.status = 'ACTIVE')"
        f" AND ({AS_OF} >= a.consent_start AND {AS_OF} < a.consent_expiry)"
        f" AND (ap.purpose_code = {DECLARED_PURPOSE} AND {_valid_at('ap')})"
        f" AND ({row}.collected_at + make_interval(days => a.data_life_days) > {AS_OF})"
        " AND EXISTS (SELECT 1 FROM consent.artefact_category_history ac WHERE ac.artefact_id = a.artefact_id"
        f" AND ac.category_code = {cat} AND {_valid_at('ac')}))"
    )


def authorises_read_sql(row: str, category: str) -> str:
    """Build the current read predicate for a row and category. Return SQL and reject invalid
    categories. No database is changed here."""
    return authorised_sql(row, category, READ_CONDITIONS)


def authorises_create_sql(row: str, category: str) -> str:
    """Build the insert predicate for a row and category. Return SQL and reject invalid categories. The
    extra evidence check prevents tagging a new row with an inactive artefact."""
    return authorised_sql(row, category, CREATE_CONDITIONS)


# The erasure role's rows are those no purpose can read, whatever the age of its transaction.
ERASE_CONDITIONS = tuple(c for c in READ_CONDITIONS
                         if c not in (Condition.PURPOSE_IN_SET, Condition.WITHIN_STALE_BOUND))


def erasable_sql(row: str, category: str) -> str:
    """Build the erasure predicate for a row and category. Return SQL and reject invalid categories. It
    excludes purpose and session-age conditions because the worker has no declared purpose."""
    return f"NOT {authorised_sql(row, category, ERASE_CONDITIONS)}"


@dataclass(frozen=True)
class Assumption:
    """A property of every database state, which the faithfulness proof may
    assume because the database cannot contain a state violating it.

    Viva: Describes a database property and the constraint or index that enforces it. It stores
    metadata and does not access a database."""

    statement: str
    # Name of the constraint or index that guarantees it. With
    # ``per_governed_table``, every governed table has one named
    # ``<table>_<enforced_by>``, because ``r`` ranges over all of them.
    enforced_by: str
    per_governed_table: bool = False


# The document schema also caps string lengths (handles 256 characters,
# purpose text 1024, signature 683; SIGNING.md section 6a item 10). Those caps
# are deliberately not assumptions: no predicate reads a handle, purpose text
# or signature, and purpose text is not even stored in PostgreSQL, so no
# schema constraint could back such an assumption, and an assumption no
# constraint enforces would let the proof rely on a state the database can
# leave. The strings the predicate does read, purpose and category codes, are
# bounded by pattern below.
ASSUMPTIONS: tuple[Assumption, ...] = (
    Assumption("a.consent_expiry > a.consent_start", "consent_artefact_check"),
    Assumption("a.data_life_days > 0", "consent_artefact_data_life_days_check"),
    Assumption("a.data_life_days <= 36500", "consent_artefact_data_life_days_max"),
    # Arithmetic and comparison inputs are finite and bounded, so evaluating the
    # predicate never raises and no row satisfies a time condition forever
    # (SIGNING.md section 6a item 8, migration 015). In the SMT encoding times
    # are integers, finite by construction; the encoder needs the bound.
    Assumption("isfinite(a.consent_start) and isfinite(a.consent_expiry)",
               "consent_artefact_window_finite"),
    Assumption("isfinite(r.collected_at) and r.collected_at < 10000-01-01T00:00:00Z",
               "collected_at_range", per_governed_table=True),
    # The sets and codes the predicate reads are bounded (SIGNING.md section
    # 6a item 10, migration 017): an encoder can model each as a finite set
    # over a finite alphabet. The caps match the document schema's maxItems.
    Assumption("count(ap) per artefact <= 32", "artefact_purpose_at_most_32"),
    Assumption("count(ac) per artefact <= 16", "artefact_category_at_most_16"),
    Assumption("purpose_code matches [A-Z_]{1,64}", "purpose_code_format"),
    Assumption("category_code matches [A-Z_]{1,64}", "data_category_code_format"),
    # Without this the solver can build two ACTIVE artefacts in one lineage and
    # report a spurious OVER_PERMISSIVE counterexample (FIXES.md item 1).
    Assumption(
        "at most one ACTIVE artefact per lineage_id",
        "consent_artefact_one_active_per_lineage",
    ),
)
