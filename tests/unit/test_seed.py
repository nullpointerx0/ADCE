from datetime import timedelta

from adce.seed.generate import (
    ANCHOR,
    DEFAULT_PRINCIPALS,
    DEFAULT_SEED,
    FIXTURE_NO_LOAN_DETAILS,
    FIXTURE_PAST_DATA_LIFE,
    closed_over_parents,
)
from adce.seed.generate import build_dataset as _build_dataset
from adce.seed.keys import CONSENT_MANAGERS

# The dataset needs a public key per Consent Manager only to load it; these
# tests never load, so they run without `make keys`.
STUB_KEYS = {stem: f"stub {stem}" for _, _, stem in CONSENT_MANAGERS}


def build_dataset(seed, principals):
    return _build_dataset(seed, principals, public_keys=STUB_KEYS)


def test_same_seed_gives_identical_data():
    assert build_dataset(7, 20).fingerprint() == build_dataset(7, 20).fingerprint()


def test_different_seed_gives_different_data():
    assert build_dataset(7, 20).fingerprint() != build_dataset(8, 20).fingerprint()


def test_governed_rows_reference_existing_artefacts():
    ds = build_dataset(7, 50)
    artefacts = {a["artefact_id"] for a in ds.consent_artefact}
    for rows in (ds.customer, ds.account, ds.txn, ds.loan_application):
        assert {r["artefact_id"] for r in rows} <= artefacts


def test_rows_collected_inside_their_artefact_window():
    ds = build_dataset(7, 50)
    artefacts = {a["artefact_id"]: a for a in ds.consent_artefact}
    for rows in (ds.customer, ds.account, ds.txn, ds.loan_application):
        for row in rows:
            a = artefacts[row["artefact_id"]]
            assert a["consent_start"] <= row["collected_at"] < a["consent_expiry"]


def test_artefacts_satisfy_schema_invariants():
    for a in build_dataset(7, 50).consent_artefact:
        assert a["consent_expiry"] > a["consent_start"]
        assert a["data_life_days"] > 0


def test_past_data_life_fixture_rows_are_past_their_life_at_anchor():
    ds = build_dataset(7, 0)
    principal = next(p for p in ds.data_principal if p["cm_handle"] == FIXTURE_PAST_DATA_LIFE)
    artefact = next(a for a in ds.consent_artefact if a["principal_id"] == principal["principal_id"])
    life = timedelta(days=artefact["data_life_days"])
    rows = [t for t in ds.txn if t["artefact_id"] == artefact["artefact_id"]]
    assert rows
    assert all(t["collected_at"] + life <= ANCHOR for t in rows)


def test_amounts_are_exact_decimals():
    ds = build_dataset(7, 10)
    assert all(t["amount"].as_tuple().exponent == -2 for t in ds.txn)


def test_successor_inherits_its_predecessors_lineage():
    ds = build_dataset(7, 0)
    by_id = {a["artefact_id"]: a for a in ds.consent_artefact}
    successors = [a for a in ds.consent_artefact if a["supersedes_id"]]
    assert successors
    for a in successors:
        assert a["lineage_id"] == by_id[a["supersedes_id"]]["lineage_id"]
    for a in ds.consent_artefact:
        if not a["supersedes_id"]:
            assert a["lineage_id"] == a["artefact_id"]


def test_governed_rows_carry_their_artefacts_lineage():
    ds = build_dataset(7, 50)
    lineage = {a["artefact_id"]: a["lineage_id"] for a in ds.consent_artefact}
    for rows in (ds.customer, ds.account, ds.txn, ds.loan_application):
        assert all(r["lineage_id"] == lineage[r["artefact_id"]] for r in rows)


def test_every_artefact_starts_inside_its_consent_managers_key_window():
    # SIGNING.md section 4: an artefact is verified with the key valid at its
    # consentStart. A key window starting after any seeded consentStart would
    # make that artefact SIGNATURE_INVALID once ingestion signs the seed.
    ds = build_dataset(DEFAULT_SEED, DEFAULT_PRINCIPALS)
    keys = {cm["cm_id"]: cm for cm in ds.consent_manager}
    for a in ds.consent_artefact:
        cm = keys[a["cm_id"]]
        assert cm["key_valid_from"] <= a["consent_start"], a["artefact_id"]
        assert cm["key_valid_to"] is None or a["consent_start"] < cm["key_valid_to"]


def test_seed_registers_one_consent_manager_per_algorithm():
    algorithms = sorted(cm["sig_alg"] for cm in build_dataset(7, 0).consent_manager)
    assert algorithms == ["ES256", "RS256"]


TABLE_CATEGORY = {"customer": "CONTACT_DETAILS", "account": "ACCOUNT_DETAILS",
                  "txn": "BANK_TRANSACTIONS", "loan_application": "LOAN_DETAILS"}


def _uncovered(ds):
    covered = {}
    for row in ds.artefact_category:
        covered.setdefault(row["artefact_id"], set()).add(row["category_code"])
    return {
        table: [r for r in getattr(ds, table) if category not in covered[r["artefact_id"]]]
        for table, category in TABLE_CATEGORY.items()
    }


def test_rows_are_written_only_under_artefacts_covering_their_category():
    # FIXES.md item 5: an uncovered row is readable by no purpose and so
    # erasable. Only F6's loan rows are uncovered, deliberately.
    ds = build_dataset(DEFAULT_SEED, DEFAULT_PRINCIPALS)
    f6 = next(p["principal_id"] for p in ds.data_principal
              if p["cm_handle"] == FIXTURE_NO_LOAN_DETAILS)
    f6_customers = {c["customer_id"] for c in ds.customer if c["principal_id"] == f6}
    uncovered = _uncovered(ds)
    assert uncovered["loan_application"]
    assert {r["customer_id"] for r in uncovered["loan_application"]} == f6_customers
    assert uncovered["customer"] == uncovered["account"] == uncovered["txn"] == []


def test_category_draws_are_closed_over_parent_rows():
    assert closed_over_parents(["BANK_TRANSACTIONS"]) == [
        "CONTACT_DETAILS", "ACCOUNT_DETAILS", "BANK_TRANSACTIONS"]
    assert closed_over_parents(["LOAN_DETAILS"]) == ["CONTACT_DETAILS", "LOAN_DETAILS"]
    assert closed_over_parents([]) == []


def test_the_fingerprint_does_not_depend_on_the_keys():
    # Keys are per deployment; the recorded seed alone fixes the fingerprint.
    other = {stem: f"other {stem}" for _, _, stem in CONSENT_MANAGERS}
    assert (build_dataset(7, 5).fingerprint()
            == _build_dataset(7, 5, public_keys=other).fingerprint())


def test_every_artefact_has_a_document_in_the_signed_format():
    # SIGNING.md section 1: what ingestion will sign once FIXES.md item 12
    # lands. A placeholder signature stands in, since only steps 1 to 3 run.
    import json

    from adce.ingest.signing import _parse, _validate_schema

    ds = build_dataset(DEFAULT_SEED, DEFAULT_PRINCIPALS)
    assert set(ds.documents) == {row["artefact_id"] for row in ds.consent_artefact}
    for document in ds.documents.values():
        signed = {**document, "signature": {"value": "AA"}}
        assert _validate_schema(_parse(json.dumps(signed))) == "CONSENT_ARTEFACT"


def test_content_digest_is_the_sha256_of_the_signing_input():
    # SIGNING.md section 6a item 5, the one definition DATA_MODEL.md and the
    # column comment (migration 020) now share.
    import hashlib

    from adce.ingest.signing import signing_input

    ds = build_dataset(DEFAULT_SEED, DEFAULT_PRINCIPALS)
    for row in ds.consent_artefact:
        expected = hashlib.sha256(signing_input(ds.documents[row["artefact_id"]])).hexdigest()
        assert row["content_digest"] == expected
