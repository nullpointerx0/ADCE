from pathlib import Path

import pytest

from adce.db.migrate import Migration, MigrationError, discover, pending

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


def test_repository_migrations_are_well_formed():
    migrations = discover(MIGRATIONS)
    assert migrations[0].version == "001"


def test_rejects_bad_file_name(tmp_path):
    (tmp_path / "001_ok.sql").write_text("SELECT 1;")
    (tmp_path / "2_bad.sql").write_text("SELECT 1;")
    with pytest.raises(MigrationError, match="NNN_description"):
        discover(tmp_path)


def test_rejects_gap_in_numbering(tmp_path):
    (tmp_path / "001_a.sql").write_text("SELECT 1;")
    (tmp_path / "003_c.sql").write_text("SELECT 1;")
    with pytest.raises(MigrationError, match="contiguous"):
        discover(tmp_path)


def test_checksum_ignores_line_endings(tmp_path):
    (tmp_path / "001_a.sql").write_bytes(b"SELECT 1;\r\nSELECT 2;\r\n")
    crlf = discover(tmp_path)[0].checksum
    (tmp_path / "001_a.sql").write_bytes(b"SELECT 1;\nSELECT 2;\n")
    assert discover(tmp_path)[0].checksum == crlf


def test_edited_applied_migration_is_refused():
    m = Migration("001", "001_a.sql", "SELECT 1;")
    with pytest.raises(MigrationError, match="edited"):
        pending([m], {"001": "0" * 64})


def test_only_unapplied_migrations_are_pending():
    a = Migration("001", "001_a.sql", "SELECT 1;")
    b = Migration("002", "002_b.sql", "SELECT 2;")
    assert pending([a, b], {"001": a.checksum}) == [b]


def test_database_ahead_of_disk_is_refused():
    a = Migration("001", "001_a.sql", "SELECT 1;")
    with pytest.raises(MigrationError, match="not on disk"):
        pending([a], {"001": a.checksum, "002": "f" * 64})
