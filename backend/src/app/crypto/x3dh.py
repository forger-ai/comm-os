"""X3DH key agreement.

Implements the X3DH protocol on top of `pynacl` (X25519) and
`cryptography` (HKDF-SHA256). Pre-key lifecycle (generation, rotation, OPK
consumption) is owned by the application layer; this module only does the
key agreement math.

The 32-byte shared secret produced here is the input to the Double
Ratchet session that handles ongoing message confidentiality and forward
secrecy.

Reference: https://signal.org/docs/specifications/x3dh/
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from nacl.bindings import crypto_scalarmult
from nacl.public import PrivateKey

X3DH_INFO = b"CommOs_X3DH_v1"
KEY_LEN = 32
F_PADDING = b"\xff" * KEY_LEN


@dataclass(frozen=True)
class X3DHActiveResult:
    """Output of the initiating side of X3DH.

    `ephemeral_public_key` and `used_one_time_prekey_id` are sent to the
    responder alongside the initial ciphertext so they can run
    `derive_passive` and recover the same shared secret.
    """

    shared_secret: bytes
    ephemeral_public_key: bytes
    associated_data: bytes
    used_one_time_prekey_id: Optional[int]


def _dh(private_key: bytes, public_key: bytes) -> bytes:
    return crypto_scalarmult(private_key, public_key)


def _kdf(km: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_LEN,
        salt=b"\x00" * KEY_LEN,
        info=X3DH_INFO,
    ).derive(F_PADDING + km)


def derive_active(
    *,
    own_identity_private: bytes,
    own_identity_public: bytes,
    contact_identity_public: bytes,
    contact_signed_prekey_public: bytes,
    contact_one_time_prekey_public: Optional[bytes] = None,
    contact_one_time_prekey_id: Optional[int] = None,
) -> X3DHActiveResult:
    """Initiating side (Alice) of X3DH against a fetched bundle.

    Generates a fresh ephemeral keypair, performs the four DH operations,
    and derives a 32-byte shared secret.
    """
    if (contact_one_time_prekey_public is None) != (
        contact_one_time_prekey_id is None
    ):
        raise ValueError(
            "Provide both `contact_one_time_prekey_public` and "
            "`contact_one_time_prekey_id` together, or neither."
        )

    ephemeral = PrivateKey.generate()
    ephemeral_priv = bytes(ephemeral)
    ephemeral_pub = bytes(ephemeral.public_key)

    dh1 = _dh(own_identity_private, contact_signed_prekey_public)
    dh2 = _dh(ephemeral_priv, contact_identity_public)
    dh3 = _dh(ephemeral_priv, contact_signed_prekey_public)
    km = dh1 + dh2 + dh3
    if contact_one_time_prekey_public is not None:
        km += _dh(ephemeral_priv, contact_one_time_prekey_public)

    return X3DHActiveResult(
        shared_secret=_kdf(km),
        ephemeral_public_key=ephemeral_pub,
        associated_data=own_identity_public + contact_identity_public,
        used_one_time_prekey_id=contact_one_time_prekey_id,
    )


def derive_passive(
    *,
    own_identity_private: bytes,
    own_signed_prekey_private: bytes,
    own_one_time_prekey_private: Optional[bytes],
    contact_identity_public: bytes,
    contact_ephemeral_public: bytes,
) -> bytes:
    """Responding side (Bob) of X3DH after receiving the initial header.

    Returns the same 32-byte shared secret that the initiator derived.
    """
    dh1 = _dh(own_signed_prekey_private, contact_identity_public)
    dh2 = _dh(own_identity_private, contact_ephemeral_public)
    dh3 = _dh(own_signed_prekey_private, contact_ephemeral_public)
    km = dh1 + dh2 + dh3
    if own_one_time_prekey_private is not None:
        km += _dh(own_one_time_prekey_private, contact_ephemeral_public)

    return _kdf(km)


def passive_associated_data(
    *,
    own_identity_public: bytes,
    contact_identity_public: bytes,
) -> bytes:
    """Reconstruct the associated data Bob authenticates against."""
    return contact_identity_public + own_identity_public
