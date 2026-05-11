"""Pre-key material generation for X3DH.

A bundle published by an identity contains:

- The long-lived identity public key (X25519).
- A signed pre-key (X25519) plus an Ed25519 signature over its public bytes.
- A pool of one-time pre-keys (X25519) consumed once each by initiating peers.

This module produces the raw key material. Persistence and bundle assembly
live in the application layer, not here.
"""

from __future__ import annotations

from dataclasses import dataclass

from nacl.public import PrivateKey
from nacl.signing import SigningKey


@dataclass(frozen=True)
class SignedPreKeyMaterial:
    key_id: int
    private_key: bytes
    public_key: bytes
    signature: bytes


@dataclass(frozen=True)
class PreKeyMaterial:
    key_id: int
    private_key: bytes
    public_key: bytes


def generate_signed_prekey(
    signing_private_key: bytes, *, key_id: int
) -> SignedPreKeyMaterial:
    """Generate a signed pre-key signed by the identity's Ed25519 key."""
    keypair = PrivateKey.generate()
    public = bytes(keypair.public_key)
    signing = SigningKey(signing_private_key)
    signature = signing.sign(public).signature
    return SignedPreKeyMaterial(
        key_id=key_id,
        private_key=bytes(keypair),
        public_key=public,
        signature=signature,
    )


def generate_one_time_prekeys(
    count: int, *, start_key_id: int = 1
) -> list[PreKeyMaterial]:
    """Generate `count` one-time pre-keys with consecutive ids."""
    if count < 0:
        raise ValueError("count must be non-negative")
    out: list[PreKeyMaterial] = []
    for offset in range(count):
        keypair = PrivateKey.generate()
        out.append(
            PreKeyMaterial(
                key_id=start_key_id + offset,
                private_key=bytes(keypair),
                public_key=bytes(keypair.public_key),
            )
        )
    return out
