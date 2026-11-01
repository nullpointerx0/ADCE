"""The JCS implementation against RFC 8785's own test data (SIGNING.md section 2).

Everything that signs or verifies depends on this, so it is tested before
anything else uses it. Vectors are read from tests/vectors/jcs, retrieved
from the RFC and its development portal; see SOURCE.md there.
"""

import json
import math
import re
import struct
from pathlib import Path

import pytest
import rfc8785

VECTORS = Path(__file__).resolve().parents[1] / "vectors" / "jcs"
RFC = (VECTORS / "rfc8785.txt").read_text(encoding="utf-8")


def _rfc_section_3_2_2_input() -> str:
    start = RFC.index("Assume the following JSON object is parsed:")
    block = RFC[start:].split("\n\n")[1]  # the indented JSON after the sentence
    return block


def _rfc_section_3_2_4_bytes() -> bytes:
    start = RFC.index("following bytes, here shown in hexadecimal notation:")
    block = RFC[start:].split("\n\n")[1]
    return bytes.fromhex(" ".join(block.split()))


def _rfc_appendix_b_rows() -> list[tuple[str, str]]:
    start = RFC.index("Appendix B.  Number Serialization Samples\n\n")
    table = RFC[start:RFC.index("Table 1: ECMAScript-Compatible", start)]
    rows = re.findall(r"^\s*\|\s*([0-9a-f]{16})\s*\|\s*(\S*)\s*\|", table, re.MULTILINE)
    assert len(rows) == 26, "Appendix B table not parsed completely"
    return rows


def test_rfc_section_3_2_example():
    data = json.loads(_rfc_section_3_2_2_input())
    assert rfc8785.dumps(data) == _rfc_section_3_2_4_bytes()


@pytest.mark.parametrize("ieee, expected", _rfc_appendix_b_rows())
def test_rfc_appendix_b_numbers(ieee, expected):
    value = struct.unpack(">d", bytes.fromhex(ieee))[0]
    if math.isnan(value) or math.isinf(value):
        assert expected == ""
        with pytest.raises(rfc8785.CanonicalizationError):
            rfc8785.dumps(value)
    else:
        assert rfc8785.dumps(value) == expected.encode()


@pytest.mark.parametrize("name", sorted(p.stem for p in (VECTORS / "portal" / "input").glob("*.json")))
def test_development_portal_vectors(name):
    data = json.loads((VECTORS / "portal" / "input" / f"{name}.json").read_bytes())
    expected = (VECTORS / "portal" / "output" / f"{name}.json").read_bytes()
    assert rfc8785.dumps(data) == expected


def test_lone_surrogate_is_refused():
    # RFC 8785 section 3.2.2.2: invalid Unicode must terminate canonicalization.
    with pytest.raises(rfc8785.CanonicalizationError):
        rfc8785.dumps({"x": "\udead"})
