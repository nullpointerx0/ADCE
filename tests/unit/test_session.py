"""The session helper refuses to open a connection without a purpose.

The DSN points at a port nothing listens on: if the helper tried to connect
before checking the purpose, these tests would raise OperationalError
instead of PurposeRequired.
"""

import pytest

from adce.db.session import PurposeRequired, purpose_session, require_purpose

UNREACHABLE = "postgresql://nobody:nothing@127.0.0.1:1/none?connect_timeout=1"


@pytest.mark.parametrize(
    "purpose",
    [
        None, "", "   ", "\t\n", 0, b"LOAN_ASSESSMENT", ["X"],
        # outside [A-Z_]{1,64}: refused before any SQL is built
        "loan_assessment", "LOAN ASSESSMENT", "LOAN1", "LOAN_ASSESSMENT\n", "X" * 65,
        "X' OR 1=1 --", "X'; SET LOCAL app.purpose = 'LOAN_ASSESSMENT'; --", "A;B", "A--B",
    ],
)
def test_refuses_missing_or_malformed_purpose_before_connecting(purpose):
    with pytest.raises(PurposeRequired), purpose_session(UNREACHABLE, purpose):
        pytest.fail("yielded a connection without a usable purpose")


@pytest.mark.parametrize("purpose", ["LOAN_ASSESSMENT", "X", "_", "A" * 64])
def test_well_formed_codes_are_accepted(purpose):
    assert require_purpose(purpose) == purpose


def test_unknown_but_well_formed_purpose_is_accepted():
    # PRD FR3.4: an unknown purpose must be declarable and then return zero
    # rows, so the helper validates shape, never membership of consent.purpose.
    assert require_purpose("NOT_A_REAL_PURPOSE") == "NOT_A_REAL_PURPOSE"
