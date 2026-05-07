"""Recovery phrases for the local identity seed.

A 24-word BIP39 English mnemonic encodes a 32-byte master seed. The seed
is the input to all identity key derivation in `app.crypto.identity`, so
restoring the same phrase on another machine reproduces the same long-
lived identity (X25519 + Ed25519 + registration id).

Pre-keys, sessions, and message history are NOT covered by the phrase.
On restore the app generates fresh pre-keys and starts new sessions.
"""

from __future__ import annotations

import re

from mnemonic import Mnemonic

SEED_BYTES = 32
PHRASE_WORDS = 24

_LANGUAGE = "english"


def _mnemonic() -> Mnemonic:
    return Mnemonic(_LANGUAGE)


def phrase_from_seed(seed: bytes) -> str:
    if len(seed) != SEED_BYTES:
        raise ValueError(f"seed must be exactly {SEED_BYTES} bytes")
    return _mnemonic().to_mnemonic(seed)


def seed_from_phrase(phrase: str) -> bytes:
    """Validate and decode a 24-word recovery phrase to a 32-byte seed."""
    normalized = " ".join(re.split(r"\s+", phrase.strip().lower())).strip()
    if not normalized:
        raise ValueError("recovery phrase is empty")
    words = normalized.split(" ")
    if len(words) != PHRASE_WORDS:
        raise ValueError(
            f"recovery phrase must have {PHRASE_WORDS} words, got {len(words)}"
        )
    instance = _mnemonic()
    if not instance.check(normalized):
        raise ValueError("recovery phrase failed BIP39 checksum")
    return bytes(instance.to_entropy(normalized))
