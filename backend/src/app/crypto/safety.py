"""Out-of-band safety number for contact verification.

Two CommOs users compare a short fingerprint derived from each side's
X25519 identity public key. If the fingerprints match — and they
verified them through a trusted side channel (in person, phone, etc.) —
they have established that no one (relay operator, network attacker)
has swapped a bundle on the wire between them.

The fingerprint is symmetric: alice and bob compute the same string
regardless of which side runs the function, because we sort the two
identity keys canonically before hashing. A fixed domain tag
(`commos-safety-v1`) keeps this digest distinct from any other use of
SHA-256 over identity keys in the system.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

DOMAIN_TAG = b"commos-safety-v1"
GROUP_LENGTH = 4
GROUPS_PER_NUMBER = 16  # 64 hex chars / 4 = 16 groups


@dataclass(frozen=True)
class SafetyNumber:
    """A pair of representations of the same fingerprint.

    `hex` is the raw 64-char SHA-256 digest, suitable for equality
    comparison (the verify endpoint takes this form). `formatted` is
    the same digest grouped 4-by-4 for visual comparison out-of-band.
    """

    hex: str
    formatted: str


def compute_safety_number(a: bytes, b: bytes) -> SafetyNumber:
    """Compute the safety number for the pair of identity public keys.

    Each input is the X25519 identity public key (32 bytes). The
    function is symmetric: `compute_safety_number(a, b) ==
    compute_safety_number(b, a)`.
    """
    if len(a) != 32 or len(b) != 32:
        raise ValueError("identity_public_key must be 32 bytes")
    lo, hi = sorted([a, b])
    digest = hashlib.sha256(lo + hi + DOMAIN_TAG).hexdigest()
    chunks = [
        digest[i : i + GROUP_LENGTH]
        for i in range(0, GROUP_LENGTH * GROUPS_PER_NUMBER, GROUP_LENGTH)
    ]
    return SafetyNumber(hex=digest, formatted=" ".join(chunks))
