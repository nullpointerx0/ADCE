"""Purpose-scoped database sessions.

Every read of governed data happens inside a transaction that has declared
its purpose. The helpers here refuse to hand out a connection without one.

This is a convenience, not the security boundary. A client that bypasses it
and never declares a purpose still gets zero rows, because the policies
compare against ``adce.compiler.semantics.DECLARED_PURPOSE``.

The purpose is set with ``set_config('app.purpose', value, true)``. The third
argument makes it transaction-local, exactly as ``SET LOCAL`` does, so it is
cleared at commit or rollback and cannot leak into the next request on a
pooled connection (CLAUDE.md invariant 4). ``SET LOCAL`` itself cannot be
used because it does not accept bind parameters, and interpolating the
purpose into SQL text would be an injection path (TESTING.md A6).
"""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.pq import TransactionStatus
from psycopg_pool import ConnectionPool


class PurposeRequired(ValueError):
    """Raised when a session is requested without a usable purpose."""


def require_purpose(purpose: object) -> str:
    if not isinstance(purpose, str) or not purpose.strip():
        raise PurposeRequired(f"a non-empty purpose code is required, got {purpose!r}")
    return purpose


@contextmanager
def purpose_transaction(conn: psycopg.Connection, purpose: str) -> Iterator[psycopg.Connection]:
    """Run one transaction on ``conn`` with ``purpose`` declared for its duration."""
    code = require_purpose(purpose)
    if conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        # Inside an open transaction, conn.transaction() would only create a
        # savepoint and the purpose would outlive this block.
        raise RuntimeError("purpose_transaction needs an idle, non-autocommit connection")
    with conn.transaction():
        conn.execute("SELECT set_config('app.purpose', %s, true)", (code,))
        yield conn


@contextmanager
def purpose_session(dsn: str, purpose: str) -> Iterator[psycopg.Connection]:
    """Open a connection and a purpose-scoped transaction on it.

    The purpose is checked before connecting, so no connection is opened
    without one.
    """
    code = require_purpose(purpose)
    with psycopg.connect(dsn) as conn, purpose_transaction(conn, code):
        yield conn


@contextmanager
def pooled_purpose_session(pool: ConnectionPool, purpose: str) -> Iterator[psycopg.Connection]:
    """Check a connection out of ``pool`` and run one purpose-scoped transaction."""
    code = require_purpose(purpose)
    with pool.connection() as conn, purpose_transaction(conn, code):
        yield conn
