"""F2 live: probing for a hidden row through constraints, before and after sealing.

    python demo/live_seal.py

An attacker as ``adce_app``, with its purpose declared and one lineage of its own, asks whether a row of another
lineage, which it may not read, exists. It does that through what PostgreSQL does not hide: a duplicate key, a foreign
key that holds, an ON CONFLICT that does nothing, a delete that is blocked. Each probe is sent twice, once aimed at a
hidden row and once at nothing, and the outcome the attacker sees is shown: in the schema as it was before migration
028 (rebuilt inside a transaction that rolls back) and in the schema as installed. One run, N = 1 per cell; the
measured success rates are in docs/evidence/*_f2/.

The last row is the residual: deleting a parent says whether it has children the session may not read, because
referential integrity has to be global. It is not closed and is shown as open. Nothing here edits src, migrations
or tests; everything it creates is removed.
"""

import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

from adce.db import config  # noqa: E402
from adce.seal import planner  # noqa: E402
from tests.helpers import drop_principal, insert_artefact, make_lineage  # noqa: E402

PURPOSE = "LOAN_ASSESSMENT"
PK = ("INSERT INTO app.txn (txn_id, account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
      " OVERRIDING SYSTEM VALUE VALUES (%s, %s, 1, now(), 'X', %s, %s)")
PLAIN = ("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
         " VALUES (%s, 1, now(), 'X', %s, %s)")


def outcome(conn, sql, params):
    with conn.transaction(force_rollback=True):
        conn.execute("SET LOCAL ROLE adce_app")
        conn.execute(f"SET LOCAL app.purpose = '{PURPOSE}'")
        try:
            cur = conn.execute(sql, params)
            return "accepted" + (f", {cur.rowcount} row" + ("s" if cur.rowcount != 1 else "")) if cur.rowcount != 1 else "accepted"
        except psycopg.Error as exc:
            return f"refused {exc.sqlstate}: {str(exc).splitlines()[0][:70]}"


def main() -> dict:
    su = psycopg.connect(config.superuser_dsn())
    principals = []
    try:
        mine, hidden = make_lineage(su, [PURPOSE]), make_lineage(su, ["CROSS_SELL"])
        principals += [mine["principal_id"], hidden["principal_id"]]
        owner = uuid.uuid4()
        principals.append(owner)
        su.execute("INSERT INTO consent.data_principal (principal_id, cm_handle) VALUES (%s, %s)", (owner, f"demo-{owner}@testcm"))
        art = insert_artefact(su, owner, [PURPOSE], categories=["ACCOUNT_DETAILS", "CONTACT_DETAILS"])
        customer = su.execute("INSERT INTO app.customer (principal_id, full_name, phone, artefact_id, lineage_id)"
                              " VALUES (%s, 'D', '+91-0', %s, %s) RETURNING customer_id", (owner, art, art)).fetchone()[0]
        with_children, without = (su.execute(
            "INSERT INTO app.account (customer_id, account_type, opened_on, artefact_id, lineage_id)"
            " VALUES (%s, 'SAVINGS', current_date, %s, %s) RETURNING account_id", (customer, art, art)).fetchone()[0] for _ in range(2))
        su.execute("INSERT INTO app.txn (account_id, amount, txn_time, merchant_category, artefact_id, lineage_id)"
                   " VALUES (%s, 1, now(), 'X', %s, %s)", (with_children, art, art))
        su.commit()
        acct = lambda lin: su.execute("SELECT account_id FROM app.txn WHERE txn_id = %s", (lin["txn_ids"][0],)).fetchone()[0]  # noqa: E731
        my_account, hidden_account, hidden_txn = acct(mine), acct(hidden), hidden["txn_ids"][0]
        free_txn = su.execute("SELECT max(txn_id) + 1000000 FROM app.txn").fetchone()[0]
        a, l = mine["artefact_id"], mine["lineage_id"]
        my_txn = mine["txn_ids"][0]
        probes = [
            ("Primary key: insert a row with a chosen id", PK, (hidden_txn, my_account, a, l), PK, (free_txn, my_account, a, l)),
            ("Primary key: insert, ON CONFLICT DO NOTHING", PK + " ON CONFLICT DO NOTHING", (hidden_txn, my_account, a, l),
             PK + " ON CONFLICT DO NOTHING", (free_txn + 1, my_account, a, l)),
            ("Foreign key: insert a row under an account", PLAIN, (hidden_account, a, l), PLAIN, (-5, a, l)),
            ("Foreign key: move a row onto an account", "UPDATE app.txn SET account_id = %s WHERE txn_id = %s", (hidden_account, my_txn),
             "UPDATE app.txn SET account_id = %s WHERE txn_id = %s", (-5, my_txn)),
            ("Delete a parent that has children the session cannot read (residual)", "DELETE FROM app.account WHERE account_id = %s",
             (with_children,), "DELETE FROM app.account WHERE account_id = %s", (without,)),
        ]
        rows = []
        for name, hs, hp, fs, fp in probes:
            with su.transaction(force_rollback=True):
                for statement in planner.unseal_sql():
                    su.execute(statement)
                before = {"hidden": outcome(su, hs, hp), "absent": outcome(su, fs, fp)}
            after = {"hidden": outcome(su, hs, hp), "absent": outcome(su, fs, fp)}
            rows.append({"probe": name, "before": before, "after": after,
                         "open_before": before["hidden"] != before["absent"], "open_after": after["hidden"] != after["absent"]})
    finally:
        su.rollback()
        for principal in principals:
            drop_principal(su, principal)
        su.commit()
        su.close()
    return {"probes": rows, "note": ("One run, N = 1 per cell. 'Before' is the schema as it was before migration 028, rebuilt inside a "
                                     "transaction that rolled back. The last probe is the residual one bit, which sealing does not close.")}


if __name__ == "__main__":
    print(json.dumps(main()))
