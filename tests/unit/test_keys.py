"""`make keys`, docs/SIGNING.md section 5. Run against a temporary directory."""

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from adce.seed import generate
from adce.seed.keys import (
    CONSENT_MANAGERS,
    KeysMissing,
    private_key_file,
    public_key_file,
    read_public_keys,
)
from adce.seed.keys import generate as generate_keys


def test_one_pair_per_consent_manager_with_the_registered_algorithm(tmp_path):
    generate_keys(tmp_path)
    for _, sig_alg, stem in CONSENT_MANAGERS:
        private = serialization.load_pem_private_key(
            (tmp_path / private_key_file(stem)).read_bytes(), password=None)
        public = (tmp_path / public_key_file(stem)).read_text()
        assert private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode() == public
        expected = rsa.RSAPrivateKey if sig_alg == "RS256" else ec.EllipticCurvePrivateKey
        assert isinstance(private, expected)


def test_keys_are_random_not_derived(tmp_path):
    generate_keys(tmp_path / "a")
    generate_keys(tmp_path / "b")
    for _, _, stem in CONSENT_MANAGERS:
        assert ((tmp_path / "a" / private_key_file(stem)).read_bytes()
                != (tmp_path / "b" / private_key_file(stem)).read_bytes())


def test_existing_keys_are_never_overwritten(tmp_path):
    generate_keys(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(FileExistsError, match="make keys"):
        generate_keys(tmp_path)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_missing_keys_name_make_keys(tmp_path):
    with pytest.raises(KeysMissing, match="make keys"):
        read_public_keys(tmp_path)


def test_seed_without_keys_fails_with_a_message_naming_make_keys(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(generate, "read_public_keys", lambda: read_public_keys(tmp_path))
    assert generate.main(["--principals", "1"]) == 2
    assert "make keys" in capsys.readouterr().err
