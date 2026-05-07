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
from app.crypto.session import (
    ActiveStartResult,
    Session,
    WireMessage,
    start_active,
    start_passive,
)
from app.crypto.x3dh import (
    X3DHActiveResult,
    derive_active,
    derive_passive,
    passive_associated_data,
)

__all__ = [
    "ActiveStartResult",
    "GeneratedIdentity",
    "PreKeyMaterial",
    "Session",
    "SignedPreKeyMaterial",
    "WireMessage",
    "X3DHActiveResult",
    "derive_active",
    "derive_passive",
    "generate_identity",
    "generate_one_time_prekeys",
    "generate_signed_prekey",
    "passive_associated_data",
    "start_active",
    "start_passive",
]
