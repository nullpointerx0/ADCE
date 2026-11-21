"""The large seed adds to the default seed and moves nothing in it.

Built in memory with stub keys, so these run in CI without a database. The
loaded large profile is checked by tests/large/ (make test-large).
"""

from adce.seed import large
from adce.seed.generate import DEFAULT_PRINCIPALS, DEFAULT_SEED, PARENT_CATEGORY
from adce.seed.generate import build_dataset as _build_dataset
from adce.seed.keys import CONSENT_MANAGERS

STUB_KEYS = {stem: f"stub {stem}" for _, _, stem in CONSENT_MANAGERS}
TABLE_CATEGORY = {"app.customer": "CONTACT_DETAILS", "app.account": "ACCOUNT_DETAILS",
                  "app.txn": "BANK_TRANSACTIONS", "app.loan_application": "LOAN_DETAILS"}


def small():
    return _build_dataset(DEFAULT_SEED, DEFAULT_PRINCIPALS, public_keys=STUB_KEYS)


def big(n=300, seed=large.LARGE_SEED):
    return large.build_large(principals=n, large_seed=seed, public_keys=STUB_KEYS)


def test_default_seed_rows_are_a_prefix_of_the_large_dataset():
    s = small()
    ds, _, _ = big()
    for (name, rows), (_, big_rows) in zip(s.tables(), ds.tables(), strict=True):
        assert big_rows[:len(rows)] == rows, name


def test_fixture_ids_and_counts_unchanged():
    def fixtures(ds):
        ids = {p["principal_id"] for p in ds.data_principal if p["cm_handle"].startswith("fixture-")}
        return ({(a["artefact_id"], a["principal_id"]) for a in ds.consent_artefact
                 if a["principal_id"] in ids},
                sum(1 for c in ds.customer if c["principal_id"] in ids))
    assert fixtures(small()) == fixtures(big()[0])


def test_same_large_seed_same_checksum_and_a_different_one_differs():
    a, ab, _ = big(200)
    b, bb, _ = big(200)
    c, cb, _ = big(200, seed=large.LARGE_SEED + 1)
    assert large.checksum(a, ab) == large.checksum(b, bb) != large.checksum(c, cb)


def test_large_handles_are_obviously_synthetic_and_distinct():
    ds, bare, _ = big()
    handles = [p["cm_handle"] for p in ds.data_principal] + [p["cm_handle"] for p in bare]
    assert len(handles) == len(set(handles))
    new = [h for h in handles if not h.startswith(("fixture-", "principal"))]
    assert new and all(h.startswith("pop-") and h.endswith("@testcm") for h in new)


def test_rows_only_in_covered_categories_and_parents_covered():
    # The default seed's rows are checked by test_seed.py; F6 there carries a
    # deliberate uncovered loan row. These are the large population's rows.
    prefix = {name: len(rows) for name, rows in small().tables()}
    ds, _, _ = big()
    covered = {}
    for row in ds.artefact_category:
        covered.setdefault(row["artefact_id"], set()).add(row["category_code"])
    current = {a["lineage_id"]: a["artefact_id"] for a in ds.consent_artefact
               if a["status"] != "SUPERSEDED"}
    for table, rows in ds.tables():
        if table not in TABLE_CATEGORY:
            continue
        for row in rows[prefix[table]:]:
            cats = covered[current[row["lineage_id"]]]
            assert TABLE_CATEGORY[table] in cats, (table, row)
    for cats in covered.values():
        for child, parent in PARENT_CATEGORY.items():
            assert child not in cats or parent in cats


def test_mix_has_every_state():
    _, bare, state_of = big(600)
    assert set(state_of.values()) == set(large.MIX["state"])
    assert len(bare) == sum(1 for s in state_of.values() if s == "no_artefact")
