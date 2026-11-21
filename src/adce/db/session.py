"""Purpose-scoped database sessions.

Every read of governed data happens inside a transaction that has declared
its purpose. The helpers here refuse to hand out a connection without one.

This is a convenience, not the security boundary. A client that bypasses it
and never declares a purpose still gets zero rows, because the policies
compare against ``adce.compiler.semantics.DECLARED_PURPOSE``.

The purpose is set with ``SET LOCAL app.purpose = '<code>'`` (CLAUDE.md
invariant 4): cleared at commit or rollback, so it cannot leak into the next
request on a pooled connection. It is a statement, so it cannot run inside
another statement, which is what keeps one statement to one purpose
(TESTING.md A5b); runtime roles cannot call set_config at all.

``SET`` takes no bind parameters, so the value is written into the statement.
Two independent guards make that safe: the code must match ``PURPOSE_PATTERN``
before it is used, and it is quoted with ``psycopg.sql.Literal``, the same
quoting the migration runner uses for passwords. Neither guard checks the code
against ``consent.purpose``: an unknown purpose must be declarable and then
return nothing (PRD FR3.4).
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg_pool import ConnectionPool

PURPOSE_PATTERN = re.compile(r"[A-Z_]{1,64}")


class PurposeRequired(ValueError):
    """Raised when a session is requested without a usable purpose."""


def require_purpose(purpose: object) -> str:
    if not isinstance(purpose, str) or not PURPOSE_PATTERN.fullmatch(purpose):
        raise PurposeRequired(
            f"a purpose code of 1 to 64 characters A-Z or _ is required, got {purpose!r}"
        )
    return purpose


def set_local_purpose(conn: psycopg.Connection, value: str) -> None:
    """Declare ``value`` as the purpose for the rest of the current transaction.

    Quotes ``value`` but does not validate it; callers go through
    ``require_purpose`` first. Kept separate so the quoting can be tested as an
    injection surface on its own.
    """
    conn.execute(sql.SQL("SET LOCAL app.purpose = {}").format(sql.Literal(value)))


@contextmanager
def purpose_transaction(conn: psycopg.Connection, purpose: str) -> Iterator[psycopg.Connection]:
    """Run one transaction on ``conn`` with ``purpose`` declared for its duration."""
    code = require_purpose(purpose)
    if conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        # Inside an open transaction, conn.transaction() would only create a
        # savepoint and the purpose would outlive this block.
        raise RuntimeError("purpose_transaction needs an idle, non-autocommit connection")
    with conn.transaction():
        set_local_purpose(conn, code)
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


def discard_all(conn: psycopg.Connection) -> None:
    """Pool reset hook: drop every session-level setting before reuse (TESTING.md A4).

    SET LOCAL already ends with its transaction. This covers code that used a
    plain SET, which would otherwise outlive the request and be inherited by
    the next one to check the connection out. DISCARD ALL cannot run inside a
    transaction block, so it runs in autocommit and the mode is restored.
    """
    autocommit = conn.autocommit
    conn.autocommit = True
    try:
        conn.execute("DISCARD ALL")
    finally:
        conn.autocommit = autocommit


def app_pool(dsn: str, **kwargs) -> ConnectionPool:
    """A connection pool whose connections are reset with DISCARD ALL on return."""
    return ConnectionPool(dsn, reset=discard_all, **kwargs)
