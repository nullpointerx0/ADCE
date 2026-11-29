"""Generate the simulated Consent Managers' key pairs, docs/SIGNING.md section 5.

    python -m adce.seed.keys        (make keys)

Writes one key pair per Consent Manager into seed/keys/, which git ignores.
The keys are random, from the operating system, and never derived from the
recorded seed: anyone holding the seed could otherwise regenerate the private
keys, which is the same exposure as committing them. So the seed determines
the fixture data, and keys are per deployment.

Refuses to overwrite existing keys. Replacing them invalidates every
signature made with them, so rotating is a deliberate act: delete the files,
then run this again.
"""

import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

# ADCE_KEYS_DIR moves them out of the source tree (a volume in the container stack); unset, they are in seed/keys/.
KEYS_DIR = Path(os.environ.get("ADCE_KEYS_DIR") or Path(__file__).resolve().parents[3] / "seed" / "keys")
# (registration number, algorithm, file stem). The public key file is
# <stem>_public.pem and the private key file <stem>_private.pem.
CONSENT_MANAGERS = [
    ("TEST-CM-0001", "RS256", "test_cm"),
    ("TEST-CM-0002", "ES256", "test_cm2_es256"),
]


class KeysMissing(Exception):
    pass


def public_key_file(stem: str) -> str:
    return f"{stem}_public.pem"


def private_key_file(stem: str) -> str:
    return f"{stem}_private.pem"


def read_public_keys(keys_dir: Path = KEYS_DIR) -> dict[str, str]:
    """Public key PEM per stem, or ``KeysMissing`` naming ``make keys``."""
    missing = [public_key_file(stem) for _, _, stem in CONSENT_MANAGERS
               if not (keys_dir / public_key_file(stem)).is_file()]
    if missing:
        raise KeysMissing(
            f"no Consent Manager keys in {keys_dir} (missing {', '.join(missing)}); "
            "run `make keys` first"
        )
    return {stem: (keys_dir / public_key_file(stem)).read_text()
            for _, _, stem in CONSENT_MANAGERS}


def _private_key(sig_alg: str):
    if sig_alg == "RS256":
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)
    if sig_alg == "ES256":
        return ec.generate_private_key(ec.SECP256R1())
    raise ValueError(f"unsupported algorithm {sig_alg!r}")


def generate(keys_dir: Path = KEYS_DIR) -> list[Path]:
    targets = [keys_dir / name for _, _, stem in CONSENT_MANAGERS
               for name in (private_key_file(stem), public_key_file(stem))]
    existing = [p.name for p in targets if p.exists()]
    if existing:
        raise FileExistsError(
            f"keys already exist in {keys_dir}: {', '.join(existing)}. They are per "
            "deployment, and replacing them invalidates every signature made with them; "
            "to rotate, delete them and run `make keys` again"
        )
    keys_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for _, sig_alg, stem in CONSENT_MANAGERS:
        key = _private_key(sig_alg)
        private = keys_dir / private_key_file(stem)
        # Created owner-only rather than chmod-ed after the fact.
        fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(key.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        public = keys_dir / public_key_file(stem)
        public.write_bytes(key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        written += [private, public]
    return written


def main() -> int:
    try:
        written = generate()
    except FileExistsError as exc:
        print(exc, file=sys.stderr)
        return 1
    for path in written:
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
