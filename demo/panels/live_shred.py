"""F3 live: crypto-shredding. A sensitive column is encrypted, a backup is taken, the person withdraws, the key is destroyed.

    python demo/panels/live_shred.py

A fresh artefact is ingested through the running API and given a customer row whose designated column
(``national_id_enc``) holds a synthetic national identifier encrypted under the lineage's key. The key lives in a key
store outside PostgreSQL. The application role reads and decrypts it. A copy of everything PostgreSQL holds about the lineage
is taken (what a base backup or WAL segment would hold). The withdrawal is then sent over HTTP; the key is destroyed; the
application role no longer reads the row, nothing decrypts, and the copy, even with the deployment key (KEK), is ciphertext only.

The last step states the limit: a copy of the key store taken before the withdrawal would still decrypt. The KEK here is a
development value (ADCE_KEK, or the compose default); a deployment keeps its own in a KMS. One run, N = 1.
Nothing here edits src, migrations or tests.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("ADCE_KEK", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")

import live_common as lc
import psycopg

from adce.crypto import shred
from adce.db import config

SECRET = "ABCDE1234F"
TXNS = 3


def main() -> dict:
    cm_id, fiduciary, key = lc.consent_manager()
    who = lc.handle("shred")
    doc = lc.artefact(cm_id, fiduciary, who)
    status, body = lc.http("POST", "/v1/artefacts", lc.signed_bytes(doc, key))
    if status != 201:
        return {"error": f"ingestion returned {status}: {body}"}
    lineage, artefact_id = body["lineageId"], doc["artefactId"]
    lc.governed_rows(lineage, artefact_id, who, TXNS)
    steps = []

    def step(actor, what, outcome, note=""):
        steps.append({"actor": actor, "what": what, "outcome": outcome, "note": note})

    def as_app():
        with psycopg.connect(config.app_dsn()) as conn, conn.transaction():
            conn.execute(f"SET LOCAL app.purpose = '{lc.PURPOSE}'")
            rows = conn.execute("SELECT lineage_id, national_id_enc FROM app.customer WHERE lineage_id = %s", (lineage,)).fetchall()
            return [shred.decrypt(conn, lin, bytes(blob)) for lin, blob in rows if blob is not None], len(rows)

    with psycopg.connect(config.superuser_dsn()) as su:
        blob = shred.encrypt(su, lineage, SECRET)
        su.execute("UPDATE app.customer SET national_id_enc = %s WHERE lineage_id = %s", (blob, lineage))
        su.commit()
        step("bank, as the superuser standing in for its loader", "stored the national identifier encrypted under this lineage's key",
             f"ciphertext {blob.hex()[:48]}... ({len(blob)} bytes)", "the key is in the key store, not in PostgreSQL")
        values, rows = as_app()
        step("application role, purpose declared", "read the row and decrypted the column", f"{rows} row, plaintext {values[0] if values else None}")
        backup = {}
        for table in ("app.customer", "consent.lineage_key"):
            with su.cursor() as cur, cur.copy(f"COPY (SELECT * FROM {table} WHERE lineage_id = '{lineage}') TO STDOUT") as copy:
                backup[table] = b"".join(bytes(chunk) for chunk in copy)
        key_store_copy = shred.export_key_document(lineage)
        step("backup (a copy of everything PostgreSQL holds about this lineage)", "taken before the withdrawal",
             f"{sum(len(v) for v in backup.values())} bytes; plaintext in it: {SECRET.encode() in b''.join(backup.values())}",
             "ciphertext and key metadata only: no key is a PostgreSQL column")
        status, wd = lc.http("POST", f"/v1/artefacts/{artefact_id}/withdraw", lc.signed_bytes(lc.withdrawal(cm_id, who, artefact_id), key))
        if status != 202:
            return {"error": f"withdrawal returned {status}: {wd}"}
        destroyed_by = wd.get("keyDestruction", {}).get("status")
        step("API", f"withdrawal committed (HTTP {status})", "key marked destroyed in the withdrawal's own transaction",
             f"key deletion by the API: {destroyed_by or 'not configured in this container'}")
        reconciled = shred.reconcile(su)
        step("reconcile (the retry for a key store that was down)", "deleted any key still in the store for a destroyed lineage",
             f"{reconciled} deleted; key still in store: {shred.key_in_store(lineage)}")
        values, rows = as_app()
        step("application role, purpose declared", "read again", f"{rows} rows, plaintext {values[0] if values else None}",
             "the policy hides the row, and nothing would decrypt it")
        direct = shred.decrypt(su, lineage, blob)
        step("anyone holding the ciphertext and the live database", "asked the module to decrypt it", f"{direct}", "a clean refusal, not an error")
        try:
            shred.decrypt_with_kek_only(lineage, bytes.fromhex(blob.hex()))
            restored = "decrypted"
        except shred.NoKey as exc:
            restored = f"refused: {exc}"
        step("attacker with the restored backup and the KEK", "tried to decrypt the ciphertext from the backup", restored,
             "the backup holds ciphertext and no key; the key store no longer has it")
        limit = shred.decrypt_with_key_document(key_store_copy, lineage, blob) if key_store_copy else None
        step("the limit: someone with a copy of the KEY STORE taken before the withdrawal", "same attempt, with that copy and the KEK",
             f"decrypts to {limit}", "the guarantee is about destruction onward, not a retroactive one")
        su.execute("DELETE FROM consent.lineage_key WHERE lineage_id = %s", (lineage,))
        su.commit()
    return {"lineage": lineage, "artefact": artefact_id, "principal": who, "steps": steps,
            "limits": ("A backup of the key store defeats it. The KEK is in the application process (a KMS or HSM in production, not built). "
                       "Lose the KEK and every designated column is unreadable. Decryption is in the application, not in a SQL function. "
                       "Only a withdrawal destroys a key; expiry deletes rows but not keys.")}


if __name__ == "__main__":
    print(json.dumps(main(), default=str))
