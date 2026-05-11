"""Encrypted local backup container for CommOs exports.

A `.commos-backup` file is the user's escape hatch: a self-contained,
seed-encrypted snapshot of their local history (contacts, messages,
channels, attachments, reactions, verifications) that can be imported
on a fresh install to recover plaintext content.

File layout (all binary, big-endian):

    [ 8 bytes ]  magic = b"COMMOSBK"
    [ 1 byte  ]  version = 0x01
    [12 bytes ]  AES-GCM nonce
    [ N bytes ]  ciphertext + 16-byte AEAD tag

The plaintext under the AEAD is a ZIP archive whose contents are
documented by `app.routers.backup`. The AEAD key is derived from the
user's BIP39 seed via HKDF-SHA256 with a domain tag distinct from any
other use of the seed (`app.crypto.blobs`, identity derivation, etc.).
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"COMMOSBK"
VERSION = 0x01
NONCE_BYTES = 12
HEADER_BYTES = len(MAGIC) + 1 + NONCE_BYTES  # 21
INFO = b"commos-backup-key-v1"


class BackupCorrupt(Exception):
    """The container header is malformed or fails authentication."""


def derive_backup_key(seed: bytes) -> bytes:
    """HKDF-SHA256(seed) → 32-byte AES-GCM key."""
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    return _hkdf(seed, INFO, 32)


def encrypt_backup(plaintext: bytes, seed: bytes) -> bytes:
    """Wrap `plaintext` in a versioned, seed-encrypted container."""
    key = derive_backup_key(seed)
    nonce = os.urandom(NONCE_BYTES)
    aead = AESGCM(key)
    ciphertext = aead.encrypt(nonce, plaintext, _associated_data())
    return MAGIC + bytes([VERSION]) + nonce + ciphertext


def decrypt_backup(blob: bytes, seed: bytes) -> bytes:
    """Validate the header and decrypt the container.

    Raises `BackupCorrupt` on any malformed-or-tampered input — that
    includes a wrong seed (since the AEAD tag won't verify).
    """
    if len(blob) < HEADER_BYTES + 16:
        raise BackupCorrupt("too_short")
    if blob[: len(MAGIC)] != MAGIC:
        raise BackupCorrupt("bad_magic")
    version = blob[len(MAGIC)]
    if version != VERSION:
        raise BackupCorrupt(f"unsupported_version:{version}")
    nonce = blob[len(MAGIC) + 1 : HEADER_BYTES]
    ciphertext = blob[HEADER_BYTES:]
    key = derive_backup_key(seed)
    aead = AESGCM(key)
    try:
        return aead.decrypt(nonce, ciphertext, _associated_data())
    except Exception as error:  # cryptography raises InvalidTag etc.
        raise BackupCorrupt("aead_failed") from error


@dataclass(frozen=True)
class BackupKeyMaterial:
    """Pre-derived key + nonce, useful for tests that need determinism."""

    key: bytes
    nonce: bytes


def _associated_data() -> bytes:
    """Domain-separating AAD bound into the AEAD tag.

    Including the magic and version in the AAD means an attacker who
    swaps the header for a future-version one cannot trick the verifier
    into honoring it: the AEAD tag was computed against this exact AAD.
    """
    return MAGIC + bytes([VERSION])


def _hkdf(seed: bytes, info: bytes, length: int) -> bytes:
    """HKDF-SHA256 with an all-zero salt (seed already has the entropy)."""
    salt = b"\x00" * hashlib.sha256().digest_size
    prk = hmac.new(salt, seed, hashlib.sha256).digest()
    okm = b""
    counter = 1
    block = b""
    while len(okm) < length:
        block = hmac.new(
            prk, block + info + bytes([counter]), hashlib.sha256
        ).digest()
        okm += block
        counter += 1
    return okm[:length]
