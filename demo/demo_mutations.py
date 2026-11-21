"""Mutations of the code on main, applied in memory and never written to src/.

As a pytest plugin (``-p demo_mutations`` with demo/ on PYTHONPATH), it
patches the running process when ADCE_DEMO_MUTATION names a code mutation;
the test process exits and the mutation goes with it.

As a script, ``python demo/demo_mutations.py <name>`` tries to reinstall the
policies rendered from a patched semantics module; since M6 the installer
proves them first and refuses (exit status 3), so nothing broken is installed. ``restore`` reinstalls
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


REFUSED = 3  # exit status when the installer's proof refuses the mutated policies


def main(name):
    import psycopg

    from adce.compiler.install import Refused, governed_tables, install

    with psycopg.connect(config.owner_dsn()) as conn:
        if name == "lifecycle-open":
            # A direct ALTER POLICY, not the installer: it shows the tests bite.
            # /v1/health and make verify report the result as not verified.
            for table in governed_tables(conn):
                conn.execute(LIFECYCLE_OPEN.format(t=table))
        else:
            POLICY[name]()
            try:
                install(conn)
            except Refused as refused:
                # Since M6 the installer proves every policy first; a broken
                # one is refused and nothing is installed.
                print(f"  policies: {name} REFUSED by the installer: {str(refused)[:300]}")
                return REFUSED
    print(f"  policies: {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
