"""Synthetic data generator.

Builds principals, artefacts and governed rows as a pure function of the
seed, then loads them. The same seed always produces byte-identical data:
ids come from the seeded RNG and every timestamp is fixed relative to
``ANCHOR``, never to the wall clock.

Loading has three steps (FIXES.md item 12, gate decision G2-13):

1. Reference data (the Consent Managers with this deployment's public keys,
   the fiduciary, the purposes), as the bootstrap superuser.
2. Every artefact through real ingestion: signed with its Consent Manager's
   private key from ``seed/keys/`` and POSTed to the FastAPI application
   in-process, so the route handlers verify the signature, store the raw
   document in MongoDB and project it as ``adce_ingest``. Withdrawn artefacts
   then receive a signed withdrawal the same way, which also queues their
   erasure tasks. Every seeded artefact therefore has evidence in MongoDB and
   ``source_doc_id`` set to its document id (CLAUDE.md invariants 5 and 9).
3. The governed rows, as the bootstrap superuser: they carry collection times
   in the past, and no ordinary role may supply ``collected_at`` (migration
   018), so the loader is the one tool allowed to write them.

Principal ids are derived from the handle (``service.principal_id_for``), the
same way ingestion derives them, so the governed rows reference the
principals ingestion creates. Each artefact's ``content_digest`` in the
dataset is the sha256 of its signing input, as ingestion computes it.

All data is synthetic. Names and phone numbers are generated placeholders.
"""

import argparse
import hashlib
import json
import random
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg

from adce.db import config
from adce.ingest import service, signing
from adce.ingest.signing import signing_input
from adce.seed.keys import (
    CONSENT_MANAGERS,
    KEYS_DIR,
    KeysMissing,
    private_key_file,
    read_public_keys,
)

ANCHOR = datetime(2026, 10, 5, tzinfo=UTC)
DEFAULT_SEED = 20261005
DEFAULT_PRINCIPALS = 200
# Before every seeded consentStart, so seeded artefacts fall inside their
# Consent Manager's key validity window once ingestion signs them (SIGNING.md
# section 4). Checked by tests/unit/test_seed.py rather than chosen by eye.
KEY_VALID_FROM = datetime(2023, 1, 1, tzinfo=UTC)
# SIGNING.md section 2: second precision, UTC, suffix Z.
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

PURPOSE_TEXT = {}  # filled below from PURPOSES

PURPOSES = [
    ("LOAN_ASSESSMENT", "Assess a loan application", 365),
    ("CROSS_SELL", "Offer other products", 90),
    ("FRAUD_MONITORING", "Detect fraudulent transactions", 730),
]
PURPOSE_TEXT.update({code: text for code, text, _ in PURPOSES})

# Created by migration 016 with each governed table's category; the seed
# only refers to them.
CATEGORIES = ["CONTACT_DETAILS", "ACCOUNT_DETAILS", "BANK_TRANSACTIONS", "LOAN_DETAILS"]
# The category of each governed table's parent row, following the foreign
# keys: an account belongs to a customer, a transaction to an account, a loan
# to a customer. A row is written only under an artefact covering its
# category (FIXES.md item 5), so a drawn category set is closed over these:
# covering transactions without the accounts they belong to would leave the
# account uncovered, erasable by the predicate and undeletable while its
# transactions exist (the foreign keys are NO ACTION, migration 008).
PARENT_CATEGORY = {
    "ACCOUNT_DETAILS": "CONTACT_DETAILS",
    "BANK_TRANSACTIONS": "ACCOUNT_DETAILS",
    "LOAN_DETAILS": "CONTACT_DETAILS",
}


def closed_over_parents(categories: list[str]) -> list[str]:
    closed = set(categories)
    for code in categories:
        while code in PARENT_CATEGORY:
            code = PARENT_CATEGORY[code]
            closed.add(code)
    return [code for code in CATEGORIES if code in closed]

# One principal per artefact state, at fixed handles, so tests can find them.
# TESTING.md section 4 lists the standard fixture set.
FIXTURE_ACTIVE = "fixture-active@testcm"
FIXTURE_WITHDRAWN = "fixture-withdrawn@testcm"
FIXTURE_EXPIRED = "fixture-expired@testcm"
FIXTURE_PAST_DATA_LIFE = "fixture-past-data-life@testcm"
FIXTURE_SUPERSEDED = "fixture-superseded@testcm"
# F6: ACTIVE and in window, every category but LOAN_DETAILS (FIXES.md item 5).
FIXTURE_NO_LOAN_DETAILS = "fixture-no-loan-details@testcm"

STATES = ["active", "withdrawn", "expired", "past_data_life"]
STATE_WEIGHTS = [70, 10, 10, 10]


@dataclass
class Dataset:
    seed: int
    consent_manager: list[dict] = field(default_factory=list)
    data_fiduciary: list[dict] = field(default_factory=list)
    purpose: list[dict] = field(default_factory=list)
    data_principal: list[dict] = field(default_factory=list)
    consent_artefact: list[dict] = field(default_factory=list)
    artefact_purpose: list[dict] = field(default_factory=list)
    artefact_category: list[dict] = field(default_factory=list)
    customer: list[dict] = field(default_factory=list)
    account: list[dict] = field(default_factory=list)
    txn: list[dict] = field(default_factory=list)
    loan_application: list[dict] = field(default_factory=list)
    # The unsigned document behind each artefact, keyed by artefact id: what
    # ingestion will sign and post once FIXES.md item 12 lands. Not a table.
    documents: dict = field(default_factory=dict)

    def tables(self) -> list[tuple[str, list[dict]]]:
        """Tables in foreign-key order, schema-qualified."""
        return [
            ("consent.consent_manager", self.consent_manager),
            ("consent.data_fiduciary", self.data_fiduciary),
            ("consent.purpose", self.purpose),
            ("consent.data_principal", self.data_principal),
            ("consent.consent_artefact", self.consent_artefact),
            ("consent.artefact_purpose", self.artefact_purpose),
            ("consent.artefact_category", self.artefact_category),
            ("app.customer", self.customer),
            ("app.account", self.account),
            ("app.txn", self.txn),
            ("app.loan_application", self.loan_application),
        ]

    def fingerprint(self) -> str:
        """sha256 over every generated value, to show two runs are identical.

        Public keys are left out: they are per deployment (``make keys``), not
        a function of the seed, so the same seed gives the same fingerprint on
        every machine (SIGNING.md section 5)."""
        digest = hashlib.sha256()
        for name, rows in self.tables():
            digest.update(name.encode())
            for row in rows:
                data = {k: v for k, v in row.items() if k != "public_key_pem"}
                digest.update(json.dumps(data, sort_keys=True, default=str).encode())
        return digest.hexdigest()


class _Builder:
    def __init__(self, seed: int, public_keys: dict[str, str]):
        self.rng = random.Random(seed)
        self.ds = Dataset(seed=seed)
        self.public_keys = public_keys
        self.lineage_of: dict[uuid.UUID, uuid.UUID] = {}
        self.categories_of: dict[uuid.UUID, set[str]] = {}
        self.next_id = {"customer": 1, "account": 1, "txn": 1, "loan_application": 1}
        self.handle_of: dict[uuid.UUID, str] = {}

    def new_id(self) -> uuid.UUID:
        return uuid.UUID(int=self.rng.getrandbits(128), version=4)

    def take_id(self, table: str) -> int:
        value = self.next_id[table]
        self.next_id[table] += 1
        return value

    def money(self, low_paise: int, high_paise: int) -> Decimal:
        return Decimal(self.rng.randint(low_paise, high_paise)).scaleb(-2)

    def between(self, start: datetime, end: datetime) -> datetime:
        span = int((end - start).total_seconds())
        return start + timedelta(seconds=self.rng.randint(0, max(span, 0)))

    def reference_data(self) -> None:
        cm_ids = []
        for number, (registration_no, sig_alg, stem) in enumerate(CONSENT_MANAGERS, start=1):
            cm_id = self.new_id()
            cm_ids.append(cm_id)
            self.ds.consent_manager.append({
                "cm_id": cm_id,
                "name": f"Test Consent Manager {number}",
                "registration_no": registration_no,
                "public_key_pem": self.public_keys[stem],
                "registered_at": KEY_VALID_FROM,
                "sig_alg": sig_alg,
                "key_valid_from": KEY_VALID_FROM,
                "key_valid_to": None,
            })
        # Seeded artefacts are all issued by the first; the second exercises
        # algorithm selection and is the issuer for multi-CM fixtures (F7).
        self.cm_id = cm_ids[0]
        self.fiduciary_id = self.new_id()
        self.ds.data_fiduciary.append({
            "fiduciary_id": self.fiduciary_id,
            "name": "Example Lending Ltd",
            "is_significant": False,
        })
        for code, description, retention in PURPOSES:
            self.ds.purpose.append(
                {"purpose_code": code, "description": description, "retention_days": retention}
            )

    def principal(self, handle: str) -> uuid.UUID:
        principal_id = service.principal_id_for(handle)
        self.handle_of[principal_id] = handle
        self.ds.data_principal.append({
            "principal_id": principal_id,
            "cm_handle": handle,
            "created_at": ANCHOR - timedelta(days=1000),
        })
        return principal_id

    def window(self, state: str) -> tuple[datetime, datetime, int]:
        """consent_start, consent_expiry and data_life_days for a state."""
        if state == "expired":
            start = datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=self.rng.randint(0, 200))
            return start, start + timedelta(days=365), 3650
        if state == "past_data_life":
            start = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=self.rng.randint(0, 60))
            return start, ANCHOR + timedelta(days=5 * 365), 30
        start = ANCHOR - timedelta(days=self.rng.randint(30, 300))
        return start, ANCHOR + timedelta(days=5 * 365 + self.rng.randint(0, 365)), 3650

    def artefact(
        self,
        principal_id: uuid.UUID,
        state: str,
        purposes: list[str],
        categories: list[str],
        status: str | None = None,
        supersedes: uuid.UUID | None = None,
    ) -> dict:
        artefact_id = self.new_id()
        start, expiry, life = self.window(state)
        # An expired artefact keeps status ACTIVE: no sweep has run yet, and the
        # policy must exclude it by time alone (TESTING.md D3).
        status = status or ("WITHDRAWN" if state == "withdrawn" else "ACTIVE")
        handle = self.handle_of[principal_id]
        # The artefact as its Consent Manager would sign it (SIGNING.md section 1).
        # Absent means absent: no "supersedes" member on a root artefact.
        document = {
            "docType": "CONSENT_ARTEFACT",
            "artefactId": str(artefact_id),
            "version": 1,
            "consentManager": {"cmId": str(self.cm_id), "handle": handle},
            "principal": {"handle": handle},
            "fiduciary": {"fiduciaryId": str(self.fiduciary_id)},
            "purposes": [{"code": code, "text": PURPOSE_TEXT[code]} for code in purposes],
            "categories": categories,
            "consentStart": start.strftime(TIMESTAMP_FORMAT),
            "consentExpiry": expiry.strftime(TIMESTAMP_FORMAT),
            "dataLifeDays": life,
        }
        if supersedes:
            document["supersedes"] = str(supersedes)
        self.ds.documents[artefact_id] = document
        row = {
            "artefact_id": artefact_id,
            "principal_id": principal_id,
            "fiduciary_id": self.fiduciary_id,
            "cm_id": self.cm_id,
            "consent_start": start,
            "consent_expiry": expiry,
            "data_life_days": life,
            "status": status,
            "supersedes_id": supersedes,
            # DECISIONS.md D4: a root is its own lineage, a successor inherits.
            "lineage_id": self.lineage_of[supersedes] if supersedes else artefact_id,
            "source_doc_id": str(artefact_id),  # the MongoDB _id ingestion uses
            # SIGNING.md section 6a item 5: sha256 of the signing input.
            "content_digest": hashlib.sha256(signing_input(document)).hexdigest(),
            "ingested_at": start,
        }
        self.lineage_of[artefact_id] = row["lineage_id"]
        self.categories_of[artefact_id] = set(categories)
        self.ds.consent_artefact.append(row)
        for code in purposes:
            self.ds.artefact_purpose.append({"artefact_id": artefact_id, "purpose_code": code})
        for code in categories:
            self.ds.artefact_category.append({"artefact_id": artefact_id, "category_code": code})
        return row

    def collected(self, artefact: dict) -> datetime:
        """A collection time inside the artefact's window and before ANCHOR."""
        end = min(artefact["consent_expiry"], ANCHOR) - timedelta(days=1)
        if artefact["data_life_days"] < 365:
            # past-data-life fixtures: collected early, so the data life has run out
            end = artefact["consent_start"] + timedelta(days=60)
        return self.between(artefact["consent_start"], end)

    def governed_rows(self, principal_id: uuid.UUID, index: int, artefacts: list[dict],
                      with_loan: bool = False) -> None:
        """Customer, accounts, transactions and loans. Rows are tagged with a
        randomly chosen artefact from ``artefacts``; usually there is one.
        A loan application is generated for about half of principals whose
        artefact covers LOAN_DETAILS. ``with_loan`` writes one whatever the
        artefact covers: F6 only, the deliberate exception."""
        pick = lambda: self.rng.choice(artefacts)
        owner = artefacts[0]
        customer_id = self.take_id("customer")
        self.ds.customer.append({
            "customer_id": customer_id,
            "principal_id": principal_id,
            "full_name": f"Synthetic Principal {index:05d}",
            "phone": f"+91-90000-{index:05d}",
            "artefact_id": owner["artefact_id"],
            "lineage_id": owner["lineage_id"],
            "collected_at": self.collected(owner),
        })
        for _ in range(self.rng.randint(1, 3)):
            account_artefact = pick()
            account_id = self.take_id("account")
            account_collected = self.collected(account_artefact)
            self.ds.account.append({
                "account_id": account_id,
                "customer_id": customer_id,
                "account_type": self.rng.choice(["SAVINGS", "CURRENT", "CREDIT_CARD"]),
                "opened_on": (account_collected - timedelta(days=self.rng.randint(0, 2000))).date(),
                "artefact_id": account_artefact["artefact_id"],
                "lineage_id": account_artefact["lineage_id"],
                "collected_at": account_collected,
            })
            for _ in range(self.rng.randint(5, 40)):
                txn_artefact = pick()
                collected = self.collected(txn_artefact)
                self.ds.txn.append({
                    "txn_id": self.take_id("txn"),
                    "account_id": account_id,
                    "amount": self.money(100, 5_000_000),
                    "txn_time": collected - timedelta(hours=self.rng.randint(0, 72)),
                    "merchant_category": self.rng.choice(
                        ["GROCERY", "FUEL", "UTILITIES", "TRAVEL", "DINING", "RENT"]
                    ),
                    "artefact_id": txn_artefact["artefact_id"],
                    "lineage_id": txn_artefact["lineage_id"],
                    "collected_at": collected,
                })
        loan_artefact = pick()
        covers_loans = "LOAN_DETAILS" in self.categories_of[loan_artefact["artefact_id"]]
        if with_loan or (covers_loans and self.rng.random() < 0.5):
            self.ds.loan_application.append({
                "application_id": self.take_id("loan_application"),
                "customer_id": customer_id,
                "amount_requested": self.money(5_000_000, 500_000_000),
                "status": self.rng.choice(["SUBMITTED", "UNDER_REVIEW", "APPROVED", "REJECTED"]),
                "artefact_id": loan_artefact["artefact_id"],
                "lineage_id": loan_artefact["lineage_id"],
                "collected_at": self.collected(loan_artefact),
            })

    def fixtures(self) -> None:
        all_categories = list(CATEGORIES)
        single_state = [
            (FIXTURE_ACTIVE, "active"),
            (FIXTURE_WITHDRAWN, "withdrawn"),
            (FIXTURE_EXPIRED, "expired"),
            (FIXTURE_PAST_DATA_LIFE, "past_data_life"),
        ]
        for index, (handle, state) in enumerate(single_state, start=1):
            principal_id = self.principal(handle)
            # LOAN_ASSESSMENT only, as in the PRD reference scenario
            artefact = self.artefact(principal_id, state, ["LOAN_ASSESSMENT"], all_categories)
            self.governed_rows(principal_id, index, [artefact])

        # Superseded pair: the old artefact covered two purposes, the new one
        # narrows to LOAN_ASSESSMENT. Rows are split between the two.
        principal_id = self.principal(FIXTURE_SUPERSEDED)
        old = self.artefact(
            principal_id, "active", ["LOAN_ASSESSMENT", "CROSS_SELL"], all_categories,
            status="SUPERSEDED",
        )
        new = self.artefact(
            principal_id, "active", ["LOAN_ASSESSMENT"], all_categories,
            supersedes=old["artefact_id"],
        )
        self.governed_rows(principal_id, len(single_state) + 1, [new, old])

        # F6: rows in all four governed tables, so the loan rows are the only
        # ones the category condition hides.
        principal_id = self.principal(FIXTURE_NO_LOAN_DETAILS)
        artefact = self.artefact(
            principal_id, "active", ["LOAN_ASSESSMENT"],
            [c for c in CATEGORIES if c != "LOAN_DETAILS"],
        )
        self.governed_rows(principal_id, len(single_state) + 2, [artefact], with_loan=True)

    def population(self, count: int) -> None:
        purpose_codes = [code for code, _, _ in PURPOSES]
        other_categories = [code for code in CATEGORIES if code != "BANK_TRANSACTIONS"]
        first_index = len(self.ds.data_principal) + 1
        for index in range(first_index, first_index + count):
            principal_id = self.principal(f"principal{index:05d}@testcm")
            state = self.rng.choices(STATES, weights=STATE_WEIGHTS)[0]
            purposes = sorted(self.rng.sample(purpose_codes, self.rng.randint(1, 3)))
            categories = closed_over_parents(
                ["BANK_TRANSACTIONS"] + self.rng.sample(other_categories, self.rng.randint(0, 3))
            )
            artefact = self.artefact(principal_id, state, purposes, categories)
            self.governed_rows(principal_id, index, [artefact])


def build_dataset(
    seed: int = DEFAULT_SEED,
    principals: int = DEFAULT_PRINCIPALS,
    public_keys: dict[str, str] | None = None,
) -> Dataset:
    keys = public_keys or read_public_keys()
    builder = _Builder(seed, keys)
    builder.reference_data()
    builder.fixtures()
    builder.population(principals)
    return builder.ds


TRUNCATE = """
TRUNCATE app.txn, app.loan_application, app.account, app.customer,
         consent.verification_result, consent.policy_version, consent.processing_log,
         consent.erasure_task, consent.consent_event, consent.withdrawal_fence, consent.artefact_category,
         consent.consent_artefact_history, consent.artefact_purpose_history, consent.artefact_category_history, consent.lineage_key,
         consent.artefact_purpose, consent.consent_artefact, consent.data_principal,
         consent.data_fiduciary, consent.consent_manager, consent.purpose
RESTART IDENTITY
"""

# Restored after the TRUNCATE, in this order (verification_result references
# policy_version), with each table's identity column.
KEPT = {
    "consent.policy_version": "policy_id",
    "consent.verification_result": "verification_id",
}

KEPT_ROWS = {
    "consent.policy_version": "generated_from IS NULL",
    "consent.verification_result": "policy_id IN (SELECT policy_id FROM kept_policy_version)",
}

IDENTITY_COLUMNS = {
    "app.customer": "customer_id",
    "app.account": "account_id",
    "app.txn": "txn_id",
    "app.loan_application": "application_id",
}


REFERENCE_TABLES = ("consent.consent_manager", "consent.data_fiduciary", "consent.purpose")
GOVERNED_TABLES = ("app.customer", "app.account", "app.txn", "app.loan_application")


def _copy(conn, ds: Dataset, tables, counts) -> None:
    rows_by_table = dict(ds.tables())
    for table in tables:
        rows = rows_by_table[table]
        counts[table] = len(rows)
        if not rows:
            continue
        columns = list(rows[0])
        with conn.cursor().copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row([row[c] for c in columns])


def _private_keys(keys_dir=KEYS_DIR) -> dict:
    from cryptography.hazmat.primitives import serialization

    keys = {}
    for registration_no, sig_alg, stem in CONSENT_MANAGERS:
        path = keys_dir / private_key_file(stem)
        if not path.exists():
            raise KeysMissing(f"no private key {path}; run `make keys`")
        keys[registration_no] = (serialization.load_pem_private_key(path.read_bytes(), None), sig_alg)
    return keys


def withdrawal_document(artefact: dict, handle: str) -> dict:
    issued = artefact["consent_start"] + timedelta(days=1)
    return {
        "docType": "CONSENT_WITHDRAWAL",
        "withdrawalId": str(uuid.uuid5(service.PRINCIPAL_NAMESPACE, f"withdrawal:{artefact['artefact_id']}")),
        "targetArtefactId": str(artefact["artefact_id"]),
        "consentManager": {"cmId": str(artefact["cm_id"]), "handle": handle},
        "issuedAt": issued.strftime(TIMESTAMP_FORMAT),
    }


def ingest_all(ds: Dataset, keys: dict) -> dict[str, int]:
    """Sign every artefact and withdrawal and POST it to the application in-process."""
    from fastapi.testclient import TestClient  # in-process: the real route handlers

    from adce.api.main import app

    registration = {cm["cm_id"]: cm["registration_no"] for cm in ds.consent_manager}
    handles = {p["principal_id"]: p["cm_handle"] for p in ds.data_principal}
    counts = {"artefacts": 0, "withdrawals": 0}
    with TestClient(app) as client:
        for row in ds.consent_artefact:  # roots precede the artefacts that supersede them
            key, alg = keys[registration[row["cm_id"]]]
            signed = signing.sign(ds.documents[row["artefact_id"]], key, alg)
            response = client.post("/v1/artefacts", content=json.dumps(signed, ensure_ascii=False).encode())
            if response.status_code != 201:
                raise RuntimeError(f"ingestion refused seeded artefact {row['artefact_id']}:"
                                   f" {response.status_code} {response.text}")
            counts["artefacts"] += 1
        for row in ds.consent_artefact:
            if row["status"] != "WITHDRAWN":
                continue
            key, alg = keys[registration[row["cm_id"]]]
            doc = signing.sign(withdrawal_document(row, handles[row["principal_id"]]), key, alg)
            response = client.post(f"/v1/artefacts/{row['artefact_id']}/withdraw",
                                   content=json.dumps(doc).encode())
            if response.status_code != 202:
                raise RuntimeError(f"ingestion refused the withdrawal of {row['artefact_id']}:"
                                   f" {response.status_code} {response.text}")
            counts["withdrawals"] += 1
    return counts


def reset_anchors() -> None:
    """Empty the audit anchor store. The chain restarted from its genesis entry with the log, so
    the anchors recorded for the old chain would read as a cut tail. A deliberate reset with the
    store's admin credential (adce.audit.anchor). An unreachable store is reported, not fatal:
    until it is reset, verification against anchors will say the chain is shorter than they record."""
    from pymongo.errors import PyMongoError

    from adce.audit import anchor
    from adce.db import config

    try:
        anchor.reset(config.anchor_admin_uri(), config.anchor_database())
        from adce.crypto import shred

        shred.reset(config.anchor_admin_uri(), config.key_database())   # F3: the seed's keys go with its data
    except PyMongoError as exc:
        print(f"warning: the anchor store was not reset ({type(exc).__name__}); run `make anchor-reset`"
              " once it is up, or verification against anchors will report a cut tail")


def load(ds: Dataset, dsn: str, keys: dict | None = None) -> dict[str, int]:
    """Replace all consent and governed data with ``ds``, the artefacts through ingestion."""
    from adce.ingest import evidence

    keys = keys or _private_keys()
    counts: dict = {}
    with psycopg.connect(dsn) as conn, conn.transaction():
        # The policy installation records are not seed data: they say which
        # installed policy text was proven (POLICY_COMPILER.md section 8). The
        # TRUNCATE must include them, because policy_version references
        # consent_artefact, so they are set aside and restored. Only records of
        # generic policies, which reference no artefact, exist to restore.
        for table, keep in KEPT_ROWS.items():
            conn.execute(f"CREATE TEMP TABLE kept_{table.split('.')[1]} ON COMMIT DROP AS"
                         f" SELECT * FROM {table} WHERE {keep}")
        conn.execute(TRUNCATE)
        # The audit chain restarts with the log (migration 023): the next event
        # is a genesis entry again.
        conn.execute("UPDATE consent.audit_chain_head SET hash = repeat('0', 64), event_id = NULL")
        for table, column in KEPT.items():
            conn.execute(f"INSERT INTO {table} OVERRIDING SYSTEM VALUE"
                         f" SELECT * FROM kept_{table.split('.')[1]}")
            conn.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', '{column}'),"
                f" (SELECT coalesce(max({column}), 0) + 1 FROM {table}), false)")
        _copy(conn, ds, REFERENCE_TABLES, counts)
    # The synthetic evidence goes with the synthetic data it records.
    evidence.reset()
    reset_anchors()
    counts.update({f"ingested {k}": v for k, v in ingest_all(ds, keys).items()})
    with psycopg.connect(dsn) as conn, conn.transaction():
        _copy(conn, ds, GOVERNED_TABLES, counts)
        # COPY wrote explicit identity values; move each sequence past them.
        for table, column in IDENTITY_COLUMNS.items():
            conn.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', '{column}'),"
                f" (SELECT coalesce(max({column}), 0) + 1 FROM {table}), false)"
            )
        for table in ("consent.data_principal", "consent.consent_artefact", "consent.artefact_purpose",
                      "consent.artefact_category", "consent.consent_event", "consent.erasure_task"):
            counts[table] = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--principals", type=int, default=DEFAULT_PRINCIPALS)
    parser.add_argument("--dsn", default=None, help="superuser DSN (default: PG_SUPERUSER_DSN)")
    args = parser.parse_args(argv)

    try:
        ds = build_dataset(args.seed, args.principals)
    except KeysMissing as exc:
        print(f"seed: {exc}", file=sys.stderr)
        return 2
    counts = load(ds, args.dsn or config.superuser_dsn())
    print(json.dumps({
        "seed": args.seed,
        "principals": args.principals,
        "anchor": ANCHOR.isoformat(),
        "fingerprint": ds.fingerprint(),
        "rows": counts,
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
