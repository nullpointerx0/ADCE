"""The unverified-install bypass stays confined to pre-M6 setup (DECISIONS.md D8).

``install.py`` refuses every policy until M6 brings verification. The one
bypass may be set only by ``make migrate`` and by this file; anywhere else,
an unverified policy could reach the database by a path no one reviewed.
"""

from pathlib import Path

import pytest
from psycopg import sql

from adce.compiler.install import UnverifiedPolicy, verify

ROOT = Path(__file__).resolve().parents[2]
BYPASS = ("pre-m6-unverified", "pre_m6_unverified")
# Where the bypass may appear. Documentation describes it and is not scanned;
# this test is about where it is set. Remove the Makefile entry at M6.
ALLOWED = {
    "src/adce/compiler/install.py",
    "Makefile",
    "tests/unit/test_install_guard.py",
    "tests/integration/test_install_refusal.py",
}
SKIP_DIRS = {".git", ".venv", "new_docs", "docs", "__pycache__", ".pytest_cache", ".ruff_cache"}
SKIP_FILES = {"README.md", "CLAUDE.md"}


def _scanned_files():
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if path.is_file() and not SKIP_DIRS.intersection(rel.parts) and rel.name not in SKIP_FILES:
            yield rel.as_posix(), path


def test_bypass_is_set_only_in_allowed_places():
    found = set()
    for rel, path in _scanned_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if any(b in text for b in BYPASS):
            found.add(rel)
    assert found <= ALLOWED, f"unverified-install bypass used outside pre-M6 setup: {found - ALLOWED}"
    assert "Makefile" in found  # non-vacuity: the scan does see the one real use


def test_bypass_is_gone_once_a_verifier_exists():
    verifier = [p for p in (ROOT / "src" / "adce" / "verifier").glob("*.py") if p.name != "__init__.py"]
    if verifier:
        assert not any(b in (ROOT / "Makefile").read_text() for b in BYPASS), (
            "a verifier exists, so make migrate must stop installing unverified policies"
        )


def test_verify_refuses_without_the_bypass():
    with pytest.raises(UnverifiedPolicy, match="M6"):
        verify("txn", sql.SQL("SELECT 1"), allow_unverified_pre_m6=False)


def test_verify_permits_with_the_bypass():
    verify("txn", sql.SQL("SELECT 1"), allow_unverified_pre_m6=True)
