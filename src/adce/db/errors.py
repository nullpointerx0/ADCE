"""The constraint error surface (F2, FEATURES_V2.md): every integrity failure looks the same.

PostgreSQL names the constraint, the key and the table in a unique, foreign-key or check violation, and
the three have different SQLSTATEs. For a governed table that tells a session more than it may know. An
application that reaches governed tables through ``adce.db`` wraps its statements in ``refusing()``: any
integrity failure becomes one ``ConstraintRefused``, with one SQLSTATE class of our own, one message and
nothing else (no detail, no hint, no constraint name, no chained cause).

This is a layer in the supported access path. PostgreSQL's native errors still reach a client that sends
SQL on its own connection: the database cannot rewrite them, so sealing (migration 028) removes the
channels that can be removed and this layer covers the application-facing surface. Timing is out of
scope: nothing here makes a refusal take the same time as an acceptance.
"""

from contextlib import contextmanager

import psycopg

# An implementation-defined class (the standard reserves classes starting with 0 to 4 and A to H).
SQLSTATE = "ZC001"
MESSAGE = "the statement was refused by a data constraint"


class ConstraintRefused(Exception):
    """One answer for every integrity failure on a governed table."""

    sqlstate = SQLSTATE

    def __init__(self):
        super().__init__(MESSAGE)


@contextmanager
def refusing():
    """Turn any PostgreSQL integrity failure inside the block into ``ConstraintRefused``."""
    try:
        yield
    except psycopg.errors.IntegrityError:
        # ``from None`` drops the chained cause: the original carries the detail this layer exists to remove.
        raise ConstraintRefused() from None
