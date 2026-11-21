"""The large demonstration seed: the default seed, unchanged, plus a larger population.

    python -m adce.seed.large --scale demo      about 5,000 more principals
    python -m adce.seed.large --scale stress    about 10 times that (optional)

The default seed (``adce.seed.generate``, seed 20261005, 200 principals) is
built first, exactly as ``make seed`` builds it, from the same RNG: the
Consent Managers, the fiduciary, every ``fixture-*`` principal and the 200
``principal*`` principals get the same ids and the same governed rows. The
larger population is then drawn from a second RNG with its own recorded seed
(``LARGE_SEED``), so adding it cannot move anything the tests, the recorded
benchmark results or the fixtures depend on.

Loading is the default seed's: every artefact and withdrawal is signed with
this clone's Consent Manager key and ingested in-process, so MongoDB holds
the raw evidence; the governed rows are written by the bootstrap superuser
with COPY, because they carry historical ``collected_at`` values no ordinary
role may supply (migration 018). One addition: principals with no artefact
at all cannot arrive through ingestion, which creates a principal only with
its first artefact, so they are written with COPY too.

Every proportion is in ``MIX`` below and is reported with the counts. All
data is synthetic: handles look like ``pop-000123@testcm``.
"""

import argparse
import hashlib
import json
import random
import sys
import time
from datetime import timedelta

import psycopg

from adce.db import config
from adce.seed import generate
from adce.seed.generate import ANCHOR, CATEGORIES, DEFAULT_PRINCIPALS, DEFAULT_SEED, Dataset
from adce.seed.keys import KeysMissing

LARGE_SEED = 20261122

# Principals added on top of the default seed, per profile.
SCALES = {"demo": 5_000, "stress": 50_000}

# Every proportion of the large population, in one place. Weights, not
# percentages: each draw is proportional to its weight.
MIX = {
    # The consent state of a principal's lineage. "superseded" is a chain of
    # two to four artefacts whose last member is ACTIVE; "no_artefact" is a
    # principal the Consent Manager registered with no consent and no rows.
    "state": {"active": 58, "withdrawn": 10, "expired": 8, "past_data_life": 7,
              "superseded": 12, "no_artefact": 5},
    # The purposes of the current artefact.
    "purposes": {
        ("LOAN_ASSESSMENT",): 40,
        ("CROSS_SELL", "LOAN_ASSESSMENT"): 25,
        ("FRAUD_MONITORING", "LOAN_ASSESSMENT"): 20,
        ("CROSS_SELL", "FRAUD_MONITORING", "LOAN_ASSESSMENT"): 15,
    },
    # Category coverage. Each set is closed over parent categories, so a
    # covered child always has a covered parent; rows are written only in
    # covered categories (FIXES.md item 5). "no_loan_details" is fixture F6's
    # shape.
    "categories": {
        "all": 60,
        "no_loan_details": 25,
        "contact_and_loans": 10,
        "contact_only": 5,
    },
    # Transactions per principal: Pareto(alpha) times scale, capped. Heavy
    # tailed on purpose, so a few principals hold thousands of rows.
    "txn_pareto_alpha": 1.6,
    "txn_pareto_scale": 24,
    "txn_cap": 15_000,
    # Accounts per principal with transactions, and the share with a loan.
    "accounts": (1, 4),
    "loan_share": 0.5,
}

CATEGORY_SETS = {
    "all": list(CATEGORIES),
    "no_loan_details": ["CONTACT_DETAILS", "ACCOUNT_DETAILS", "BANK_TRANSACTIONS"],
    "contact_and_loans": ["CONTACT_DETAILS", "LOAN_DETAILS"],
    "contact_only": ["CONTACT_DETAILS"],
}

POP_HANDLE = "pop-{:06d}@testcm"


def _draw(rng: random.Random, weights: dict):
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys])[0]


class _LargeBuilder(generate._Builder):
    """Continues a default-seed builder with a second RNG."""

    def __init__(self, base: generate._Builder, large_seed: int):
        self.__dict__.update(base.__dict__)
        self.rng = random.Random(large_seed)
        self.bare_principals: list[dict] = []
        self.state_of: dict[str, str] = {}

    def population_large(self, count: int) -> None:
        for n in range(1, count + 1):
            handle = POP_HANDLE.format(n)
            state = _draw(self.rng, MIX["state"])
            self.state_of[handle] = state
            if state == "no_artefact":
                self.bare_principals.append({
                    "principal_id": generate.service.principal_id_for(handle),
                    "cm_handle": handle,
                    "created_at": ANCHOR - timedelta(days=1000),
                })
                continue
            principal_id = self.principal(handle)
            purposes = list(_draw(self.rng, MIX["purposes"]))
            categories = CATEGORY_SETS[_draw(self.rng, MIX["categories"])]
            if state == "superseded":
                chain = []
                for position in range(self.rng.randint(2, 4)):
                    # Older members covered more purposes; the chain narrows or
                    # changes them. Categories stay the same along a lineage,
                    # so the current artefact's coverage closes every row.
                    member_purposes = (sorted(set(purposes) | {"CROSS_SELL"})
                                       if position == 0 else purposes)
                    chain.append(self.artefact(
                        principal_id, "active", member_purposes, categories,
                        supersedes=chain[-1]["artefact_id"] if chain else None))
                for older in chain[:-1]:
                    older["status"] = "SUPERSEDED"
                artefacts = list(reversed(chain))  # current first: it owns the customer row
            else:
                artefacts = [self.artefact(principal_id, state, purposes, categories)]
            self.rows_large(principal_id, n, artefacts, set(categories))

    def rows_large(self, principal_id, n: int, artefacts: list[dict], covered: set[str]) -> None:
        pick = lambda: self.rng.choice(artefacts)
        owner = artefacts[0]
        customer_id = self.take_id("customer")
        self.ds.customer.append({
            "customer_id": customer_id,
            "principal_id": principal_id,
            "full_name": f"Synthetic Person {n:06d}",
            "phone": f"+00-000-{n:06d}",
            "artefact_id": owner["artefact_id"],
            "lineage_id": owner["lineage_id"],
            "collected_at": self.collected(owner),
        })
        if "ACCOUNT_DETAILS" in covered:
            accounts = []
            for _ in range(self.rng.randint(*MIX["accounts"])):
                account_artefact = pick()
                account_id = self.take_id("account")
                collected = self.collected(account_artefact)
                accounts.append(account_id)
                self.ds.account.append({
                    "account_id": account_id,
                    "customer_id": customer_id,
                    "account_type": self.rng.choice(["SAVINGS", "CURRENT", "CREDIT_CARD"]),
                    "opened_on": (collected - timedelta(days=self.rng.randint(0, 2000))).date(),
                    "artefact_id": account_artefact["artefact_id"],
                    "lineage_id": account_artefact["lineage_id"],
                    "collected_at": collected,
                })
            if "BANK_TRANSACTIONS" in covered:
                total = min(int(self.rng.paretovariate(MIX["txn_pareto_alpha"])
                                * MIX["txn_pareto_scale"]), MIX["txn_cap"])
                for _ in range(total):
                    txn_artefact = pick()
                    collected = self.collected(txn_artefact)
                    self.ds.txn.append({
                        "txn_id": self.take_id("txn"),
                        "account_id": self.rng.choice(accounts),
                        "amount": self.money(100, 5_000_000),
                        "txn_time": collected - timedelta(hours=self.rng.randint(0, 72)),
                        "merchant_category": self.rng.choice(
                            ["GROCERY", "FUEL", "UTILITIES", "TRAVEL", "DINING", "RENT"]),
                        "artefact_id": txn_artefact["artefact_id"],
                        "lineage_id": txn_artefact["lineage_id"],
                        "collected_at": collected,
                    })
        if "LOAN_DETAILS" in covered and self.rng.random() < MIX["loan_share"]:
            loan_artefact = pick()
            self.ds.loan_application.append({
                "application_id": self.take_id("loan_application"),
                "customer_id": customer_id,
                "amount_requested": self.money(5_000_000, 500_000_000),
                "status": self.rng.choice(["SUBMITTED", "UNDER_REVIEW", "APPROVED", "REJECTED"]),
                "artefact_id": loan_artefact["artefact_id"],
                "lineage_id": loan_artefact["lineage_id"],
                "collected_at": self.collected(loan_artefact),
            })


def build_large(scale: str = "demo", large_seed: int = LARGE_SEED, principals: int | None = None,
                public_keys: dict[str, str] | None = None) -> tuple[Dataset, list[dict], dict]:
    """The default seed's dataset, then the large population on top.

    Returns the dataset, the principals with no artefact, and the state drawn
    for each large-population handle."""
    keys = public_keys or generate.read_public_keys()
    base = generate._Builder(DEFAULT_SEED, keys)
    base.reference_data()
    base.fixtures()
    base.population(DEFAULT_PRINCIPALS)
    builder = _LargeBuilder(base, large_seed)
    builder.population_large(SCALES[scale] if principals is None else principals)
    return builder.ds, builder.bare_principals, builder.state_of


def checksum(ds: Dataset, bare: list[dict]) -> str:
    """The dataset fingerprint extended with the principals that have no artefact."""
    digest = hashlib.sha256(ds.fingerprint().encode())
    for row in bare:
        digest.update(json.dumps(row, sort_keys=True, default=str).encode())
    return digest.hexdigest()


def load_large(ds: Dataset, bare: list[dict], dsn: str) -> dict:
    counts = generate.load(ds, dsn)
    with psycopg.connect(dsn) as conn, conn.transaction():
        if bare:
            columns = list(bare[0])
            with conn.cursor().copy(
                    f"COPY consent.data_principal ({', '.join(columns)}) FROM STDIN") as copy:
                for row in bare:
                    copy.write_row([row[c] for c in columns])
        counts["consent.data_principal"] = conn.execute(
            "SELECT count(*) FROM consent.data_principal").fetchone()[0]
    with psycopg.connect(dsn, autocommit=True) as conn:
        # Fresh statistics, so the planner sees the large tables as large.
        conn.execute("ANALYZE")
    return counts


def mix_report(ds: Dataset, bare: list[dict], state_of: dict) -> dict:
    states: dict[str, int] = {}
    for state in state_of.values():
        states[state] = states.get(state, 0) + 1
    per_principal: dict = {}
    account_owner = {a["account_id"]: a["customer_id"] for a in ds.account}
    for t in ds.txn:
        c = account_owner[t["account_id"]]
        per_principal[c] = per_principal.get(c, 0) + 1
    sizes = sorted(per_principal.values())
    return {
        "large_population_by_state": dict(sorted(states.items())),
        "txn_per_customer_with_txns": {
            "customers": len(sizes), "min": sizes[0] if sizes else 0,
            "median": sizes[len(sizes) // 2] if sizes else 0, "max": sizes[-1] if sizes else 0,
            "over_1000": sum(1 for s in sizes if s > 1000)},
        "principals_without_artefact": len(bare),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scale", choices=sorted(SCALES), default="demo")
    parser.add_argument("--large-seed", type=int, default=LARGE_SEED)
    parser.add_argument("--principals", type=int, default=None,
                        help="override the profile's population size")
    parser.add_argument("--dsn", default=None, help="superuser DSN (default: PG_SUPERUSER_DSN)")
    parser.add_argument("--build-only", action="store_true", help="build and report; load nothing")
    args = parser.parse_args(argv)

    started = time.perf_counter()
    try:
        ds, bare, state_of = build_large(args.scale, args.large_seed, args.principals)
    except KeysMissing as exc:
        print(f"seed-large: {exc}", file=sys.stderr)
        return 2
    built = time.perf_counter() - started
    report = {
        "scale": args.scale,
        "default_seed": DEFAULT_SEED,
        "default_principals": DEFAULT_PRINCIPALS,
        "large_seed": args.large_seed,
        "large_principals": args.principals or SCALES[args.scale],
        "anchor": ANCHOR.isoformat(),
        "mix": {k: ({" + ".join(p): w for p, w in v.items()} if k == "purposes" else v)
                for k, v in MIX.items()},
        "checksum": checksum(ds, bare),
        "generated": mix_report(ds, bare, state_of),
        "build_seconds": round(built, 1),
    }
    if not args.build_only:
        dsn = args.dsn or config.superuser_dsn()
        report["rows"] = load_large(ds, bare, dsn)
        report["load_seconds"] = round(time.perf_counter() - started - built, 1)
        with psycopg.connect(dsn) as conn:
            report["database_bytes"] = conn.execute(
                "SELECT pg_database_size(current_database())").fetchone()[0]
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
