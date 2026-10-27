"""The session helper refuses to open a connection without a purpose.

The DSN points at a port nothing listens on: if the helper tried to connect
before checking the purpose, these tests would raise OperationalError
instead of PurposeRequired.
"""

import pytest

from adce.db.session import PurposeRequired, purpose_session, require_purpose

UNREACHABLE = "postgresql://nobody:nothing@127.0.0.1:1/none?connect_timeout=1"


@pytest.mark.parametrize("purpose", [None, "", "   ", "\t\n", 0, b"LOAN_ASSESSMENT", ["X"]])
def test_refuses_missing_or_invalid_purpose_before_connecting(purpose):
    with pytest.raises(PurposeRequired), purpose_session(UNREACHABLE, purpose):
        pytest.fail("yielded a connection without a purpose")


def test_require_purpose_returns_code_unchanged():
    assert require_purpose("LOAN_ASSESSMENT") == "LOAN_ASSESSMENT"


def test_injection_string_is_passed_through_as_data():
    # The helper does not try to sanitise; the value is bound as a parameter
    # and simply matches no purpose code (TESTING.md A6).
    assert require_purpose("X' OR 1=1 --") == "X' OR 1=1 --"
