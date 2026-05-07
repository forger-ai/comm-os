"""Identity key generation and recovery for CommOs.

The local identity is rooted in a single 32-byte master seed:

- The seed is generated randomly by `generate_identity()` on first setup.
- The seed is encoded as a 24-word BIP39 phrase for backup and recovery
  (see `app.crypto.recovery`).
- The X25519 identity keypair, the Ed25519 signing keypair, and the
  14-bit registration id are all derived deterministically from the
  seed via HKDF-SHA256 with versioned context strings.

Bytes returned here are raw 32-byte representations and are stored
opaquely in the local SQLite database. Pre-keys (signed pre-key plus
one-time pre-keys) are NOT derived from the seed: they live in
`app.crypto.prekeys`, are random per generation, and are regenerated on
restore.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from nacl.public import PrivateKey
from nacl.signing import SigningKey

SEED_BYTES = 32
REGISTRATION_ID_BITS = 14
REGISTRATION_ID_MASK = (1 << REGISTRATION_ID_BITS) - 1

_IDENTITY_INFO = b"CommOs_seed_to_identity_v1"
_SIGNING_INFO = b"CommOs_seed_to_signing_v1"
_REGISTRATION_INFO = b"CommOs_seed_to_registration_v1"


@dataclass(frozen=True)
class GeneratedIdentity:
    """Identity material derived from a master seed, ready to persist."""

    seed: bytes
    identity_private_key: bytes
    identity_public_key: bytes
    signing_private_key: bytes
    signing_public_key: bytes
    registration_id: int


def _hkdf(seed: bytes, *, info: bytes, length: int) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=b"\x00" * 32,
        info=info,
    ).derive(seed)


def derive_identity_from_seed(seed: bytes) -> GeneratedIdentity:
    """Derive the long-lived identity material from a 32-byte master seed.

    Same seed in -> same identity out, on any machine.
    """
    if len(seed) != SEED_BYTES:
        raise ValueError(f"seed must be exactly {SEED_BYTES} bytes")

    identity_priv_bytes = _hkdf(seed, info=_IDENTITY_INFO, length=32)
    signing_priv_bytes = _hkdf(seed, info=_SIGNING_INFO, length=32)
    registration_bytes = _hkdf(seed, info=_REGISTRATION_INFO, length=2)
    registration_id = int.from_bytes(registration_bytes, "big") & REGISTRATION_ID_MASK

    identity_priv = PrivateKey(identity_priv_bytes)
    signing_priv = SigningKey(signing_priv_bytes)

    return GeneratedIdentity(
        seed=seed,
        identity_private_key=bytes(identity_priv),
        identity_public_key=bytes(identity_priv.public_key),
        signing_private_key=bytes(signing_priv),
        signing_public_key=bytes(signing_priv.verify_key),
        registration_id=registration_id,
    )


def generate_identity() -> GeneratedIdentity:
    """Generate a fresh identity with a new random master seed."""
    return derive_identity_from_seed(secrets.token_bytes(SEED_BYTES))
