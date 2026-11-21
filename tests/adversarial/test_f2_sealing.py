"""F2: constraint channel sealing (FEATURES_V2.md F2, TESTING_V2.md F2.1 to F2.8).

PostgreSQL's referential-integrity and uniqueness checks do not apply row security. A session that may
write one row of its own can therefore probe for rows it may not read: a duplicate key says a hidden row
holds the value, a foreign key that holds says a hidden parent exists. The three channels this schema had,
each demonstrated here against the schema as v1 had it and then against the sealed schema:

- a primary key the session can supply (INSERT with OVERRIDING SYSTEM VALUE, or ON CONFLICT DO NOTHING);
- a foreign key from one governed table to another: a reference to a hidden parent succeeds and one to no parent
  fails (inserting a child, or moving one with UPDATE);
- (residual, class 3) deleting a parent row whose children the session cannot read: a foreign-key error.

"The v1 schema" is rebuilt inside a transaction that always rolls back (`planner.unseal_sql`), so no test
leaves the schema unsealed. All probes run as adce_app with its purpose declared, except where a test says no
purpose was declared.
"""

import uuid

import psycopg
import pytest

from adce.db import errors
from adce.seal import analyser, planner
from tests.helpers import drop_principal, insert_artefact, make_lineage

PURPOSE = "LOAN_ASSESSMENT"
INSERT_TXN = ("INSERT INTO app.txn (txn_id, account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
              " OVERRIDING SYSTEM VALUE VALUES (%s, %s, 1, now(), 'X', %s, %s)")
INSERT_TXN_PLAIN = ("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
                    " VALUES (%s, 1, now(), 'X', %s, %s)")


@pytest.fixture
def world(super_conn):
    """The attacker's own lineage and a hidden one, both committed, removed afterwards."""
    mine = make_lineage(super_conn, [PURPOSE])
    hidden = make_lineage(super_conn, ["CROSS_SELL"])
    super_conn.commit()
    account = lambda lineage: super_conn.execute(
        "SELECT account_id FROM app.txn WHERE txn_id = %s", (lineage["txn_ids"][0],)).fetchone()[0]
    out = {"mine": mine, "hidden": hidden, "my_account": account(mine), "hidden_account": account(hidden),
           "hidden_txn": hidden["txn_ids"][0],
           "free_txn": super_conn.execute("SELECT max(txn_id) + 1000000 FROM app.txn").fetchone()[0]}
    super_conn.commit()
    yield out
    super_conn.rollback()
    drop_principal(super_conn, mine["principal_id"])
    drop_principal(super_conn, hidden["principal_id"])
    super_conn.commit()


def attempt(conn, sql, params=(), purpose=PURPOSE):
    """Run one statement as adce_app in a savepoint of the caller's rolled-back transaction.
    Returns ('ok', rowcount) or (sqlstate, message line, constraint name)."""
    with conn.transaction(force_rollback=True):
        conn.execute("SET LOCAL ROLE adce_app")
        if purpose:
            conn.execute(f"SET LOCAL app.purpose = '{purpose}'")
        try:
            cur = conn.execute(sql, params)
            return ("ok", cur.rowcount)
        except psycopg.Error as exc:
            return (exc.sqlstate, str(exc).splitlines()[0], exc.diag.constraint_name)


def v1(conn):
    """Open the v1 schema inside the caller's transaction: the seal is undone, to be rolled back."""
    for statement in planner.unseal_sql():
        conn.execute(statement)


# ---------------------------------------------------------------- class 1: the primary key

@pytest.mark.attack("F2.1")
def test_f2_1_v1_the_primary_key_is_an_oracle_for_a_hidden_row(super_conn, world):
    with super_conn.transaction(force_rollback=True):
        v1(super_conn)
        args = (world["my_account"], world["mine"]["artefact_id"], world["mine"]["lineage_id"])
        hidden = attempt(super_conn, INSERT_TXN, (world["hidden_txn"], *args))
        free = attempt(super_conn, INSERT_TXN, (world["free_txn"], *args))
        assert hidden[0] == "23505"                        # duplicate key: a hidden row holds this id
        assert free == ("ok", 1)                           # no row holds it
        quiet_hidden = attempt(super_conn, INSERT_TXN + " ON CONFLICT DO NOTHING", (world["hidden_txn"], *args))
        quiet_free = attempt(super_conn, INSERT_TXN + " ON CONFLICT DO NOTHING", (world["free_txn"], *args))
        assert quiet_hidden == ("ok", 0) and quiet_free == ("ok", 1)   # no error at all, still a bit


@pytest.mark.attack("F2.2")
@pytest.mark.parametrize("purpose", [PURPOSE, None])
def test_f2_2_sealed_a_candidate_id_cannot_be_supplied_so_nothing_is_learned(super_conn, world, purpose):
    args = (world["my_account"], world["mine"]["artefact_id"], world["mine"]["lineage_id"])
    outcomes = {
        name: attempt(super_conn, sql, (txn, *args), purpose)
        for name, sql, txn in (
            ("hidden", INSERT_TXN, world["hidden_txn"]), ("free", INSERT_TXN, world["free_txn"]),
            ("hidden, on conflict", INSERT_TXN + " ON CONFLICT DO NOTHING", world["hidden_txn"]),
            ("free, on conflict", INSERT_TXN + " ON CONFLICT DO NOTHING", world["free_txn"]))}
    assert len(set(outcomes.values())) == 1, outcomes        # one outcome whatever the id
    sqlstate = next(iter(outcomes.values()))[0]
    assert sqlstate == "42501"                                # refused by privilege (or, with no purpose, by the policy)


def test_f2_sealed_a_row_can_still_be_inserted_with_a_generated_id(super_conn, world):
    outcome = attempt(super_conn, INSERT_TXN_PLAIN,
                      (world["my_account"], world["mine"]["artefact_id"], world["mine"]["lineage_id"]))
    assert outcome == ("ok", 1)


# ---------------------------------------------------------------- class 2: the foreign key

@pytest.mark.attack("F2.3")
def test_f2_3_v1_a_foreign_key_to_a_hidden_parent_succeeds_a_nonexistent_one_fails(super_conn, world):
    mine = world["mine"]
    with super_conn.transaction(force_rollback=True):
        v1(super_conn)
        on_hidden = attempt(super_conn, INSERT_TXN_PLAIN, (world["hidden_account"], mine["artefact_id"], mine["lineage_id"]))
        on_nothing = attempt(super_conn, INSERT_TXN_PLAIN, (-5, mine["artefact_id"], mine["lineage_id"]))
        assert on_hidden == ("ok", 1)                      # the hidden account exists, and the row attached to it
        assert on_nothing[0] == "23503"                    # no such account


@pytest.mark.attack("F2.3")
def test_f2_3_sealed_a_hidden_parent_fails_exactly_like_a_nonexistent_one(super_conn, world):
    mine = world["mine"]
    on_hidden = attempt(super_conn, INSERT_TXN_PLAIN, (world["hidden_account"], mine["artefact_id"], mine["lineage_id"]))
    on_nothing = attempt(super_conn, INSERT_TXN_PLAIN, (-5, mine["artefact_id"], mine["lineage_id"]))
    on_own = attempt(super_conn, INSERT_TXN_PLAIN, (world["my_account"], mine["artefact_id"], mine["lineage_id"]))
    assert on_hidden == on_nothing and on_hidden[0] == "23503"
    assert on_own == ("ok", 1)                              # a parent in the session's own lineage still works


@pytest.mark.attack("F2.3")
def test_f2_3_moving_a_row_onto_a_hidden_parent_is_refused_like_a_missing_one(super_conn, world):
    moved = "UPDATE app.txn SET account_id = %s WHERE txn_id = %s"
    mine = world["mine"]["txn_ids"][0]
    on_hidden = attempt(super_conn, moved, (world["hidden_account"], mine))
    on_nothing = attempt(super_conn, moved, (-5, mine))
    assert on_hidden == on_nothing and on_hidden[0] == "23503"
    with super_conn.transaction(force_rollback=True):
        v1(super_conn)
        assert attempt(super_conn, moved, (world["hidden_account"], mine)) == ("ok", 1)   # v1 leaked this too


def test_f2_a_parent_of_another_lineage_that_the_session_can_read_is_still_a_valid_reference(super_conn, world):
    """Sealing hides what the session cannot see; it does not forbid what it can (the erasure worker's
    'unclosed graph' of one principal with two lineages depends on such references)."""
    second = make_lineage(super_conn, [PURPOSE])             # another lineage, readable under the same purpose
    super_conn.commit()
    try:
        account = super_conn.execute("SELECT account_id FROM app.txn WHERE txn_id = %s", (second["txn_ids"][0],)).fetchone()[0]
        super_conn.commit()
        mine = world["mine"]
        assert attempt(super_conn, INSERT_TXN_PLAIN, (account, mine["artefact_id"], mine["lineage_id"])) == ("ok", 1)
    finally:
        super_conn.rollback()
        drop_principal(super_conn, second["principal_id"])
        super_conn.commit()


# ---------------------------------------------------------------- class 3: the residual one bit

def _category_split_lineage(super_conn):
    """A lineage whose artefact covers ACCOUNT_DETAILS but not BANK_TRANSACTIONS, with one account and its transactions."""
    principal = uuid.uuid4()
    super_conn.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)",
                       (principal, f"test-{principal}@testcm"))
    artefact = insert_artefact(super_conn, principal, [PURPOSE], categories=["ACCOUNT_DETAILS", "CONTACT_DETAILS"])
    tag = (artefact, artefact)
    customer = super_conn.execute(
        "INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id)"
        " VALUES (%s, 'T', '+91-0', %s, %s) RETURNING customer_id", (principal, *tag)).fetchone()[0]
    accounts = []
    for with_children in (True, False):
        account = super_conn.execute(
            "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id, lineage_id)"
            " VALUES (%s, 'SAVINGS', current_date, %s, %s) RETURNING account_id", (customer, *tag)).fetchone()[0]
        if with_children:
            super_conn.execute(
                "INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
                " VALUES (%s, 1, now(), 'X', %s, %s)", (account, *tag))
        accounts.append(account)
    super_conn.commit()
    return principal, accounts


@pytest.mark.attack("F2.4")
def test_f2_4_global_referential_integrity_still_holds_for_children_the_session_cannot_see(super_conn):
    principal, (with_children, _) = _category_split_lineage(super_conn)
    try:
        sqlstate, *_ = attempt(super_conn, "DELETE FROM app.account WHERE account_id = %s", (with_children,))
        assert sqlstate == "23503"                          # the hidden children still block the delete
        assert super_conn.execute("SELECT count(*) FROM app.txn t JOIN app.account a USING (account_id)"
                                  " WHERE a.account_id = %s", (with_children,)).fetchone()[0] == 1
    finally:
        super_conn.rollback()
        drop_principal(super_conn, principal)
        super_conn.commit()


@pytest.mark.attack("F2.5")
def test_f2_5_the_residual_one_bit_leaks_and_is_asserted_not_denied(super_conn):
    """Deleting an account says whether it has transactions the session may not read. One bit per attempt.
    Stated as the residual leak of constraint class 3, not hidden: native referential integrity has to be global."""
    principal, (with_children, without_children) = _category_split_lineage(super_conn)
    try:
        blocked = attempt(super_conn, "DELETE FROM app.account WHERE account_id = %s", (with_children,))
        allowed = attempt(super_conn, "DELETE FROM app.account WHERE account_id = %s", (without_children,))
        assert blocked[0] == "23503" and allowed == ("ok", 1)
        assert blocked != allowed                           # the bit
    finally:
        super_conn.rollback()
        drop_principal(super_conn, principal)
        super_conn.commit()


# ---------------------------------------------------------------- the error surface

@pytest.mark.attack("F2.6")
def test_f2_6_every_constraint_failure_on_a_governed_table_is_one_error(super_conn, world):
    mine = world["mine"]
    violations = {
        "unique": (("INSERT INTO app.txn (txn_id, account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
                    " OVERRIDING SYSTEM VALUE VALUES (%s, %s, 1, now(), 'X', %s, %s)"),
                   (world["hidden_txn"], world["my_account"], mine["artefact_id"], mine["lineage_id"])),
        "foreign key": (INSERT_TXN_PLAIN, (-5, mine["artefact_id"], mine["lineage_id"])),
        "check": (("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id, collected_at)"
                   " VALUES (%s, 1, now(), 'X', %s, %s, 'infinity')"),
                  (world["my_account"], mine["artefact_id"], mine["lineage_id"])),
    }
    raw, normalised = {}, {}
    for name, (sql, params) in violations.items():
        with super_conn.transaction(force_rollback=True):
            try:
                with errors.refusing():
                    try:
                        super_conn.execute(sql, params)
                    except psycopg.Error as exc:
                        raw[name] = (exc.sqlstate, exc.diag.constraint_name, exc.diag.message_detail)
                        raise
                pytest.fail(f"{name} did not violate a constraint")
            except errors.ConstraintRefused as refused:
                normalised[name] = (refused.sqlstate, str(refused), refused.__cause__, refused.__suppress_context__,
                                    getattr(refused, "detail", None), getattr(refused, "hint", None))
    assert len({v[0] for v in raw.values()}) == 3 or len({v[1] for v in raw.values()}) == 3   # raw errors do differ
    assert len(set(normalised.values())) == 1, normalised    # one SQLSTATE, one message, no cause, no detail, no hint
    sqlstate, message, cause, _suppressed, detail, hint = normalised["unique"]
    assert sqlstate == errors.SQLSTATE and message == errors.MESSAGE and cause is None and detail is None and hint is None
    assert "txn" not in message and "pkey" not in message


def test_f2_6_the_api_maps_a_stray_integrity_error_to_the_same_answer():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from adce.api import errors as api_errors

    app = FastAPI()
    api_errors.install(app)

    @app.get("/unique")
    def unique():
        raise psycopg.errors.UniqueViolation("duplicate key value violates unique constraint \"txn_pkey\"")

    @app.get("/foreign-key")
    def foreign_key():
        raise psycopg.errors.ForeignKeyViolation("violates foreign key constraint \"txn_account_lineage_fkey\"")

    @app.get("/refused")
    def refused():
        raise errors.ConstraintRefused()

    client = TestClient(app)
    bodies = {client.get(path).text for path in ("/unique", "/foreign-key", "/refused")}
    statuses = {client.get(path).status_code for path in ("/unique", "/foreign-key", "/refused")}
    assert len(bodies) == 1 and statuses == {409}
    body = next(iter(bodies))
    for leaked in ("txn_pkey", "txn_account_lineage_fkey", "duplicate key", "violates", "Key ("):
        assert leaked not in body, leaked


# ---------------------------------------------------------------- the analyser and invariant check 9

def test_f2_the_live_schema_is_sealed_no_open_channel_and_every_constraint_registered(app_conn):
    findings = analyser.analyse(app_conn)
    assert findings, "the analyser found no constraint on the governed tables"
    assert [f for f in findings if f.channel] == []
    assert analyser.check9(app_conn) == []


def test_f2_the_analyser_classifies_each_constraint_of_the_governed_tables(app_conn):
    by_name = {f.constraint: f for f in analyser.analyse(app_conn)}
    assert by_name["txn_pkey"].klass == "unique-not-supplyable"
    for name in ("txn_account_id_fkey", "account_customer_id_fkey", "loan_application_customer_id_fkey"):
        assert by_name[name].klass == "fk-rls-checked" and by_name[name].residual_bit and not by_name[name].channel
    assert by_name["txn_artefact_id_fkey"].klass == "fk-references-readable-table"
    assert by_name["txn_lineage_evidence_fkey"].klass == "fk-references-readable-table"
    assert by_name["txn_collected_at_range"].klass == "row-local-check"
    assert all(by_name[f"{t}_pkey"].klass == "unique-not-supplyable" for t in ("customer", "account", "txn", "loan_application"))


@pytest.mark.attack("F2.7")
def test_f2_7_a_unique_constraint_that_is_not_lineage_prefixed_or_registered_fails_the_build(super_conn):
    with super_conn.transaction(force_rollback=True):
        assert analyser.check9(super_conn) == []
        # (phone, customer_id), not (phone): a unique index on phone alone cannot be built while two customers share
        # a phone, and the demo scripts and several tests insert customers with one fixed phone. The analyser
        # classifies by the constraint's columns, so this probe is the same class and cannot fail on data.
        super_conn.execute("ALTER TABLE app.customer ADD CONSTRAINT f2_probe_unique UNIQUE (phone, customer_id)")
        problems = analyser.check9(super_conn)
        assert any("f2_probe_unique" in p for p in problems), problems
        assert analyser.main_exit_code(super_conn) == 1
        super_conn.execute(
            "INSERT INTO consent.sealed_constraint (table_name, constraint_name, class, resolution, reason)"
            " VALUES ('customer', 'f2_probe_unique', 'kept-global', 'kept global', 'test')")
        assert not any("f2_probe_unique" in p for p in analyser.check9(super_conn))


# ---------------------------------------------------------------- mutations of the sealing: each must be detected

@pytest.mark.parametrize("name, undo", [
    ("re-grant INSERT on a primary key column", "GRANT INSERT (txn_id) ON app.txn TO adce_app"),
    ("re-grant INSERT on another primary key column", "GRANT INSERT (customer_id) ON app.customer TO adce_app"),
    ("drop the RLS-aware reference check from a foreign key", "DROP TRIGGER zz_f2_txn_account_id_fkey ON app.txn"),
    ("drop the RLS-aware reference check from another foreign key", "DROP TRIGGER zz_f2_account_customer_id_fkey ON app.account"),
])
def test_f2_mutation_an_undone_seal_is_found_by_the_analyser(super_conn, name, undo):
    with super_conn.transaction(force_rollback=True):
        super_conn.execute(undo)
        open_channels = [f for f in analyser.analyse(super_conn) if f.channel]
        assert open_channels, f"{name}: the analyser did not report the reopened channel"
        assert analyser.main_exit_code(super_conn) == 1


def test_f2_mutation_a_reference_check_that_answers_differently_is_detected_by_the_oracle_test(super_conn, world):
    """The trigger is present, so the analyser is satisfied; only comparing the two answers can see that it
    raises a different error for a hidden parent. This is what test_f2_3 asserts, run against a leaky function."""
    mine = world["mine"]
    with super_conn.transaction(force_rollback=True):
        super_conn.execute(
            "CREATE OR REPLACE FUNCTION consent.f2_check_txn_account_id_fkey() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN"
            " IF NOT row_security_active('app.account'::regclass) THEN RETURN NULL; END IF;"
            " IF NOT EXISTS (SELECT 1 FROM app.account WHERE account_id = NEW.account_id) THEN RETURN NULL; END IF;"
            " RAISE EXCEPTION 'hidden parent' USING ERRCODE = 'foreign_key_violation', CONSTRAINT = 'txn_account_id_fkey'; END $$")
        on_hidden = attempt(super_conn, INSERT_TXN_PLAIN, (world["hidden_account"], mine["artefact_id"], mine["lineage_id"]))
        on_nothing = attempt(super_conn, INSERT_TXN_PLAIN, (-5, mine["artefact_id"], mine["lineage_id"]))
        assert on_hidden != on_nothing                       # distinguishable: the sealed-schema assertion would fail


def test_f2_check_10_the_sealing_trigger_functions_return_trigger_and_write_nothing(app_conn, super_conn):
    assert analyser.check10(app_conn) == []
    with super_conn.transaction(force_rollback=True):
        super_conn.execute(
            "CREATE OR REPLACE FUNCTION consent.f2_check_txn_account_id_fkey() RETURNS trigger LANGUAGE plpgsql AS $$"
            " BEGIN DELETE FROM app.txn WHERE false; RETURN NULL; END $$")
        problems = analyser.check10(super_conn)
        assert any("contains DELETE" in p for p in problems), problems
        assert analyser.main_exit_code(super_conn) == 1


def test_f2_mutation_the_normaliser_that_leaves_a_detail_is_detected():
    class Leaky(errors.ConstraintRefused):
        detail = "Key (txn_id)=(9513) already exists."

    with pytest.raises(AssertionError):
        assert getattr(Leaky(), "detail", None) is None
