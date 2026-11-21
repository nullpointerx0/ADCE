"""Mutations of the code on main, applied in memory and never written to src/.

As a pytest plugin (``-p demo_mutations`` with demo/ on PYTHONPATH), it
patches the running process when ADCE_DEMO_MUTATION names a code mutation;
the test process exits and the mutation goes with it.

As a script, ``python demo/demo_mutations.py <name>`` reinstalls the
policies rendered from a patched semantics module. ``restore`` reinstalls
them from the unpatched module, which is exactly what ``make migrate``
installs.
"""

import json
import os
import sys

from adce.compiler import semantics
from adce.db import config

# --- code mutations, inside the pytest process -----------------------------


def _naive_quoting():
    from adce.db import session

    def set_local_purpose(conn, value):
        conn.execute(f"SET LOCAL app.purpose = '{value}'")

    session.set_local_purpose = set_local_purpose


def _no_prefix():
    from adce.ingest import signing

    real = signing.signing_input
    prefix_length = {t: len(f"{signing.FORMAT_PREFIX}:{t}:") for t in signing.DOC_TYPES}

    def signing_input(document):
        return real(document)[prefix_length[document["docType"]]:]

    signing.signing_input = signing_input


def _json_dumps_not_jcs():
    from adce.ingest import signing

    class SortedJsonDumps:
        CanonicalizationError = signing.rfc8785.CanonicalizationError

        @staticmethod
        def dumps(value):
            return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()

    signing.rfc8785 = SortedJsonDumps


CODE = {"naive-quoting": _naive_quoting, "no-prefix": _no_prefix,
        "json-dumps": _json_dumps_not_jcs}


def pytest_configure(config):
    name = os.environ.get("ADCE_DEMO_MUTATION")
    if name:
        CODE[name]()


# --- policy mutations, reinstalled ----------------------------------------

def _patch_conjunct(condition, rendering):
    real = semantics.conjunct_sql

    def conjunct_sql(c, row, category):
        return rendering(row) if c is condition else real(c, row, category)

    semantics.conjunct_sql = conjunct_sql


POLICY = {
    "no-category": lambda: _patch_conjunct(semantics.Condition.CATEGORY_COVERED,
                                           lambda row: "true"),
    "now": lambda: setattr(semantics, "NOW", "now()"),
    "artefact-id": lambda: _patch_conjunct(semantics.Condition.LINEAGE,
                                           lambda row: f"a.artefact_id = {row}.artefact_id"),
    "restore": lambda: None,
}

LIFECYCLE_OPEN = "ALTER POLICY {t}_lifecycle_select ON app.{t} USING (true)"


def main(name):
    import logging

    import psycopg

    from adce.compiler.install import governed_tables, install

    logging.disable(logging.WARNING)  # the installer's pre-M6 warning, every time
    with psycopg.connect(config.owner_dsn()) as conn:
        if name == "lifecycle-open":
            for table in governed_tables(conn):
                conn.execute(LIFECYCLE_OPEN.format(t=table))
        else:
            POLICY[name]()
            install(conn, allow_unverified_pre_m6=True)
    print(f"  policies: {name}")


if __name__ == "__main__":
    main(sys.argv[1])
