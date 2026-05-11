"""Sender Keys: per-sender, per-channel symmetric ratchet.

Implements the group-confidentiality construction described in ADR 0002.
Each sender maintains a `SenderKeyState` for every channel they write
to: a chain key that ratchets per message, a separate Ed25519 signing
keypair that proves authorship, and a random distribution id that
identifies this generation of the sender's key.

A receiver mirrors a `ReceiverState` per (channel, sender, distribution
id) tuple and derives message keys forward as needed, with a small
bounded cache for messages that arrive slightly out of order.

This module owns the chain math only. Higher-level fan-out, SKDM
delivery via the 1:1 Double Ratchet, and persistence in SQLite live in
the application layer.
"""

from __future__ import annotations

import base64
import os
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, hmac
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

DISTRIBUTION_ID_SIZE = 16
CHAIN_KEY_SIZE = 32
AES_GCM_NONCE_SIZE = 12

_CHAIN_ADVANCE_BYTE = b"\x02"
_MESSAGE_KEY_BYTE = b"\x01"

MAX_FORWARD_SKIP = 256
MAX_SKIPPED_KEYS = 100


# ── Authentication failures ─────────────────────────────────────────────────


class GroupAuthenticationFailed(Exception):
    """The signature on the group ciphertext failed to verify."""


class GroupDecryptionFailed(Exception):
    """The AEAD failed to authenticate or decrypt."""


class GroupOutOfOrder(Exception):
    """The message iteration is too far ahead of the receiver's chain."""


class GroupKeyUnavailable(Exception):
    """The receiver lacks the message key for the requested iteration."""


# ── State ──────────────────────────────────────────────────────────────────


@dataclass
class SenderKeyState:
    """Local state for a sender's chain in a single channel.

    Owned only by the sender; never shared. The public-facing snapshot is
    a `SenderKeyDistribution`, produced via `distribution_from_state`.
    """

    distribution_id: bytes
    signing_private_key: bytes
    signing_public_key: bytes
    chain_key: bytes
    iteration: int = 0


@dataclass(frozen=True)
class SenderKeyDistribution:
    """The public part of a sender's chain, distributed via SKDMs."""

    distribution_id: bytes
    iteration: int
    chain_key: bytes
    signing_public_key: bytes

    def to_dict(self) -> Dict[str, Any]:
        return {
            "distribution_id": self.distribution_id.hex(),
            "iteration": self.iteration,
            "chain_key": self.chain_key.hex(),
            "signing_public_key": self.signing_public_key.hex(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SenderKeyDistribution":
        return cls(
            distribution_id=bytes.fromhex(data["distribution_id"]),
            iteration=data["iteration"],
            chain_key=bytes.fromhex(data["chain_key"]),
            signing_public_key=bytes.fromhex(data["signing_public_key"]),
        )


@dataclass
class ReceiverState:
    """Per-(channel, sender, distribution) state on the receiving side."""

    distribution_id: bytes
    signing_public_key: bytes
    chain_key: bytes
    next_iteration: int = 0
    skipped_keys: Dict[int, bytes] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "distribution_id": self.distribution_id.hex(),
            "signing_public_key": self.signing_public_key.hex(),
            "chain_key": self.chain_key.hex(),
            "next_iteration": self.next_iteration,
            "skipped_keys": {
                str(k): base64.b64encode(v).decode("ascii")
                for k, v in self.skipped_keys.items()
            },
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ReceiverState":
        return cls(
            distribution_id=bytes.fromhex(data["distribution_id"]),
            signing_public_key=bytes.fromhex(data["signing_public_key"]),
            chain_key=bytes.fromhex(data["chain_key"]),
            next_iteration=data["next_iteration"],
            skipped_keys={
                int(k): base64.b64decode(v)
                for k, v in data.get("skipped_keys", {}).items()
            },
        )


@dataclass(frozen=True)
class GroupCiphertext:
    """A signed, encrypted channel message ready to fan out via the relay."""

    distribution_id: bytes
    iteration: int
    ciphertext: bytes
    signature: bytes

    def to_dict(self) -> Dict[str, Any]:
        return {
            "distribution_id": self.distribution_id.hex(),
            "iteration": self.iteration,
            "ciphertext_b64": base64.b64encode(self.ciphertext).decode("ascii"),
            "signature": self.signature.hex(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GroupCiphertext":
        return cls(
            distribution_id=bytes.fromhex(data["distribution_id"]),
            iteration=data["iteration"],
            ciphertext=base64.b64decode(data["ciphertext_b64"]),
            signature=bytes.fromhex(data["signature"]),
        )


# ── Chain math ──────────────────────────────────────────────────────────────


def _hmac32(key: bytes, data: bytes) -> bytes:
    h = hmac.HMAC(key, hashes.SHA256())
    h.update(data)
    return h.finalize()


def _derive_message_key(chain_key: bytes) -> bytes:
    return _hmac32(chain_key, _MESSAGE_KEY_BYTE)


def _advance_chain_key(chain_key: bytes) -> bytes:
    return _hmac32(chain_key, _CHAIN_ADVANCE_BYTE)


def _sign_input(distribution_id: bytes, iteration: int, ciphertext: bytes) -> bytes:
    return distribution_id + iteration.to_bytes(8, "big") + ciphertext


# ── Public surface ──────────────────────────────────────────────────────────


def generate_sender_key() -> SenderKeyState:
    """Mint a fresh sender key with a random distribution id and chain."""
    signing = SigningKey.generate()
    return SenderKeyState(
        distribution_id=secrets.token_bytes(DISTRIBUTION_ID_SIZE),
        signing_private_key=bytes(signing),
        signing_public_key=bytes(signing.verify_key),
        chain_key=secrets.token_bytes(CHAIN_KEY_SIZE),
        iteration=0,
    )


def distribution_from_state(state: SenderKeyState) -> SenderKeyDistribution:
    """Snapshot the public side of a sender state for SKDM delivery."""
    return SenderKeyDistribution(
        distribution_id=state.distribution_id,
        iteration=state.iteration,
        chain_key=state.chain_key,
        signing_public_key=state.signing_public_key,
    )


def encrypt_group(
    state: SenderKeyState,
    plaintext: bytes,
    associated_data: bytes,
) -> GroupCiphertext:
    """Encrypt one message at the sender's current iteration. Mutates state.

    The chain advances after each call so iteration N's message key is
    forward-secret with respect to iteration N+1's chain key.
    """
    message_key = _derive_message_key(state.chain_key)
    nonce = os.urandom(AES_GCM_NONCE_SIZE)
    sealed = AESGCM(message_key).encrypt(nonce, plaintext, associated_data)
    ciphertext = nonce + sealed

    iteration = state.iteration
    signature = SigningKey(state.signing_private_key).sign(
        _sign_input(state.distribution_id, iteration, ciphertext)
    ).signature

    state.chain_key = _advance_chain_key(state.chain_key)
    state.iteration = iteration + 1

    return GroupCiphertext(
        distribution_id=state.distribution_id,
        iteration=iteration,
        ciphertext=ciphertext,
        signature=signature,
    )


def receiver_from_distribution(skd: SenderKeyDistribution) -> ReceiverState:
    """Initialize a receiver state from an SKDM."""
    return ReceiverState(
        distribution_id=skd.distribution_id,
        signing_public_key=skd.signing_public_key,
        chain_key=skd.chain_key,
        next_iteration=skd.iteration,
        skipped_keys={},
    )


def decrypt_group(
    state: ReceiverState,
    message: GroupCiphertext,
    associated_data: bytes,
) -> bytes:
    """Verify, derive the message key, and decrypt. Mutates state."""
    if message.distribution_id != state.distribution_id:
        raise GroupAuthenticationFailed("distribution_id_mismatch")

    try:
        VerifyKey(state.signing_public_key).verify(
            _sign_input(state.distribution_id, message.iteration, message.ciphertext),
            message.signature,
        )
    except (BadSignatureError, ValueError) as error:
        raise GroupAuthenticationFailed("signature_invalid") from error

    if message.iteration < state.next_iteration:
        cached = state.skipped_keys.pop(message.iteration, None)
        if cached is None:
            raise GroupKeyUnavailable(
                f"message_key_for_iteration_{message.iteration}_unavailable"
            )
        message_key = cached
    else:
        gap = message.iteration - state.next_iteration
        if gap > MAX_FORWARD_SKIP:
            raise GroupOutOfOrder(
                f"forward_skip_too_large:{gap}_max_{MAX_FORWARD_SKIP}"
            )

        for skipped in range(state.next_iteration, message.iteration):
            state.skipped_keys[skipped] = _derive_message_key(state.chain_key)
            state.chain_key = _advance_chain_key(state.chain_key)

        message_key = _derive_message_key(state.chain_key)
        state.chain_key = _advance_chain_key(state.chain_key)
        state.next_iteration = message.iteration + 1

        # Bounded cache: drop oldest skipped keys when over the limit.
        while len(state.skipped_keys) > MAX_SKIPPED_KEYS:
            oldest = min(state.skipped_keys)
            del state.skipped_keys[oldest]

    if len(message.ciphertext) < AES_GCM_NONCE_SIZE:
        raise GroupDecryptionFailed("ciphertext_too_short")
    nonce = message.ciphertext[:AES_GCM_NONCE_SIZE]
    body = message.ciphertext[AES_GCM_NONCE_SIZE:]
    try:
        return AESGCM(message_key).decrypt(nonce, body, associated_data)
    except InvalidTag as error:
        raise GroupDecryptionFailed("aead_authentication_failed") from error


# ── Convenience for SQLite persistence ──────────────────────────────────────


def serialize_sender_state(state: SenderKeyState) -> Dict[str, Any]:
    return {
        "distribution_id": state.distribution_id.hex(),
        "signing_private_key": state.signing_private_key.hex(),
        "signing_public_key": state.signing_public_key.hex(),
        "chain_key": state.chain_key.hex(),
        "iteration": state.iteration,
    }


def deserialize_sender_state(data: Dict[str, Any]) -> SenderKeyState:
    return SenderKeyState(
        distribution_id=bytes.fromhex(data["distribution_id"]),
        signing_private_key=bytes.fromhex(data["signing_private_key"]),
        signing_public_key=bytes.fromhex(data["signing_public_key"]),
        chain_key=bytes.fromhex(data["chain_key"]),
        iteration=data["iteration"],
    )
