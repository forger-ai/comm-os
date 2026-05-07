"""Identity key generation for CommOs.

The identity is a pair of long-lived keys:
- An X25519 keypair used for Diffie-Hellman during X3DH and the Double Ratchet.
- An Ed25519 keypair used to sign published pre-keys so contacts can verify
  authenticity before completing X3DH.

Bytes returned here are raw 32-byte representations and are stored opaquely
in the local SQLite database.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from nacl.public import PrivateKey
from nacl.signing import SigningKey

REGISTRATION_ID_BITS = 14
"""Signal convention: registration id is a 14-bit unsigned integer."""


@dataclass(frozen=True)
class GeneratedIdentity:
    """Freshly generated identity material, ready to persist."""

    identity_private_key: bytes
    identity_public_key: bytes
    signing_private_key: bytes
    signing_public_key: bytes
    registration_id: int


def generate_identity() -> GeneratedIdentity:
    """Generate a new identity for the local installation.

    Called exactly once per installation. Subsequent calls produce different
    identities and must not overwrite an existing one without explicit
    user-confirmed reset.
    """
    identity_private = PrivateKey.generate()
    identity_public = identity_private.public_key

    signing_private = SigningKey.generate()
    signing_public = signing_private.verify_key

    registration_id = secrets.randbits(REGISTRATION_ID_BITS)

    return GeneratedIdentity(
        identity_private_key=bytes(identity_private),
        identity_public_key=bytes(identity_public),
        signing_private_key=bytes(signing_private),
        signing_public_key=bytes(signing_public),
        registration_id=registration_id,
    )
