"""Per-file blob encryption used by attachments.

Each file gets its own random 32-byte AES-256-GCM key. The plaintext is
encrypted with a random 12-byte nonce, and the wire format is just
`nonce || aead_ciphertext_with_tag`. The key travels inside the
end-to-end encrypted message envelope (Double Ratchet for 1:1, Sender
Keys for channels), so the relay sees only the opaque ciphertext.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES = 32
NONCE_BYTES = 12


@dataclass(frozen=True)
class EncryptedBlob:
    key: bytes
    ciphertext: bytes


class BlobAuthenticationFailed(Exception):
    """The AEAD tag did not verify on decrypt."""


def encrypt_blob(plaintext: bytes) -> EncryptedBlob:
    """Mint a fresh key and encrypt `plaintext` under AES-256-GCM.

    The 12-byte random nonce is prepended to the AEAD output so the
    on-the-wire shape is `nonce || ciphertext_with_tag`.
    """
    key = secrets.token_bytes(KEY_BYTES)
    nonce = os.urandom(NONCE_BYTES)
    sealed = AESGCM(key).encrypt(nonce, plaintext, None)
    return EncryptedBlob(key=key, ciphertext=nonce + sealed)


def decrypt_blob(key: bytes, ciphertext: bytes) -> bytes:
    if len(key) != KEY_BYTES:
        raise BlobAuthenticationFailed("key_must_be_32_bytes")
    if len(ciphertext) < NONCE_BYTES:
        raise BlobAuthenticationFailed("ciphertext_too_short")
    nonce = ciphertext[:NONCE_BYTES]
    body = ciphertext[NONCE_BYTES:]
    try:
        return AESGCM(key).decrypt(nonce, body, None)
    except InvalidTag as error:
        raise BlobAuthenticationFailed("aead_authentication_failed") from error
