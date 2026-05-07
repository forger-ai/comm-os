"""CommOs cryptographic module.

Owns all key material and protocol state. Other modules treat this as an
opaque service and never inspect raw bytes.
"""

from app.crypto.identity import GeneratedIdentity, generate_identity
from app.crypto.prekeys import (
    PreKeyMaterial,
    SignedPreKeyMaterial,
    generate_one_time_prekeys,
    generate_signed_prekey,
)

__all__ = [
    "GeneratedIdentity",
    "PreKeyMaterial",
    "SignedPreKeyMaterial",
    "generate_identity",
    "generate_one_time_prekeys",
    "generate_signed_prekey",
]
