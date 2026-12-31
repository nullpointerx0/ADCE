"""The pre-M6 unverified-install bypass is gone (DECISIONS.md D8).

Until the verifier existed, ``make migrate`` installed policies through one
documented bypass. Now every installation is proven first, so the bypass must
not reappear anywhere it could be set: an unverified policy would then reach
the database by a path no one reviewed. Documentation may still describe its
history and is not scanned.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BYPASS = ("pre-m6-unverified", "pre_m6_unverified", "allow_unverified")
SKIP_DIRS = {".git", ".venv", "docs", "evidence", "__pycache__", ".pytest_cache", ".ruff_cache", ".ai", ".claude",
             ".obsidian"}
SKIP_FILES = {"README.md", "CLAUDE.md", "test_install_guard.py"}


def _scanned_files():
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if path.is_file() and not SKIP_DIRS.intersection(rel.parts) and rel.name not in SKIP_FILES:
            yield rel.as_posix(), path


def test_the_unverified_install_bypass_is_gone():
    found = set()
    scanned = 0
    for rel, path in _scanned_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        scanned += 1
        if any(b in text for b in BYPASS):
            found.add(rel)
    assert scanned > 50  # non-vacuity: the scan does read the repository
    assert not found, f"unverified-install bypass reappeared in: {sorted(found)}"


def test_make_migrate_installs_through_the_verifier():
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "python -m adce.compiler.install --dsn" in makefile
