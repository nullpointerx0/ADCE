from datetime import timedelta

from adce.seed.generate import (
    ANCHOR,
    DEFAULT_PRINCIPALS,
    DEFAULT_SEED,
    FIXTURE_PAST_DATA_LIFE,
    build_dataset,
)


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
