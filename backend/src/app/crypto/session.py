"""Double Ratchet session glue.

Wraps `python-doubleratchet` with concrete subclasses bound to libsodium
X25519, AES-256-GCM, and HKDF-SHA256. The ratchet state is opaque to the
rest of the app: the public API exposes only `start_active`,
`start_passive`, `encrypt`, `decrypt`, and serialize/restore helpers.

Ratchet state is serialized to JSON and persisted as bytes in the
`Session.state` column.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from doubleratchet import (
    AEAD,
    AuthenticationFailedException,
    DecryptionFailedException,
    DiffieHellmanRatchet,
    DoubleRatchet,
    EncryptedMessage,
    Header,
    KDF,
)
from doubleratchet.types import JSONObject
from nacl.bindings import crypto_scalarmult
from nacl.public import PrivateKey

DR_KDF_INFO = b"CommOs_DR_v1"
DR_CHAIN_CONSTANT = b"\x01"
DOS_PROTECTION_THRESHOLD = 50
MAX_SKIPPED_MESSAGE_KEYS = 100
AES_GCM_NONCE_SIZE = 12


class _NaclKDF(KDF):
    @staticmethod
    async def derive(key: bytes, data: bytes, length: int) -> bytes:
        return HKDF(
            algorithm=hashes.SHA256(),
            length=length,
            salt=key,
            info=DR_KDF_INFO,
        ).derive(data)


class _AESGCMAEAD(AEAD):
    @staticmethod
    async def encrypt(plaintext: bytes, key: bytes, associated_data: bytes) -> bytes:
        nonce = os.urandom(AES_GCM_NONCE_SIZE)
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, associated_data)
        return nonce + ciphertext

    @staticmethod
    async def decrypt(ciphertext: bytes, key: bytes, associated_data: bytes) -> bytes:
        if len(ciphertext) < AES_GCM_NONCE_SIZE:
            raise DecryptionFailedException("ciphertext too short")
        nonce = ciphertext[:AES_GCM_NONCE_SIZE]
        body = ciphertext[AES_GCM_NONCE_SIZE:]
        try:
            return AESGCM(key).decrypt(nonce, body, associated_data)
        except InvalidTag as error:
            raise AuthenticationFailedException(
                "AEAD authentication failed"
            ) from error


class _NaclDHRatchet(DiffieHellmanRatchet):
    @staticmethod
    def _generate_priv() -> bytes:
        return bytes(PrivateKey.generate())

    @staticmethod
    def _derive_pub(priv: bytes) -> bytes:
        return bytes(PrivateKey(priv).public_key)

    @staticmethod
    def _perform_diffie_hellman(own_priv: bytes, other_pub: bytes) -> bytes:
        return crypto_scalarmult(own_priv, other_pub)


class _CommOsDoubleRatchet(DoubleRatchet):
    @staticmethod
    def _build_associated_data(associated_data: bytes, header: Header) -> bytes:
        return b"".join(
            [
                len(associated_data).to_bytes(4, "big"),
                associated_data,
                len(header.ratchet_pub).to_bytes(4, "big"),
                header.ratchet_pub,
                header.previous_sending_chain_length.to_bytes(4, "big"),
                header.sending_chain_length.to_bytes(4, "big"),
            ]
        )


_RATCHET_KWARGS = {
    "diffie_hellman_ratchet_class": _NaclDHRatchet,
    "root_chain_kdf": _NaclKDF,
    "message_chain_kdf": _NaclKDF,
    "message_chain_constant": DR_CHAIN_CONSTANT,
    "dos_protection_threshold": DOS_PROTECTION_THRESHOLD,
    "max_num_skipped_message_keys": MAX_SKIPPED_MESSAGE_KEYS,
    "aead": _AESGCMAEAD,
}


@dataclass(frozen=True)
class WireMessage:
    """A Double Ratchet message ready to ship to the relay."""

    ratchet_pub: bytes
    previous_sending_chain_length: int
    sending_chain_length: int
    ciphertext: bytes


@dataclass(frozen=True)
class ActiveStartResult:
    ratchet: "Ratchet"
    initial_message: WireMessage


def _to_wire(message: EncryptedMessage) -> WireMessage:
    return WireMessage(
        ratchet_pub=message.header.ratchet_pub,
        previous_sending_chain_length=message.header.previous_sending_chain_length,
        sending_chain_length=message.header.sending_chain_length,
        ciphertext=message.ciphertext,
    )


def _from_wire(message: WireMessage) -> EncryptedMessage:
    return EncryptedMessage(
        header=Header(
            ratchet_pub=message.ratchet_pub,
            previous_sending_chain_length=message.previous_sending_chain_length,
            sending_chain_length=message.sending_chain_length,
        ),
        ciphertext=message.ciphertext,
    )


class Ratchet:
    """Opaque wrapper around an active Double Ratchet session.

    Named `Ratchet` rather than `Session` to avoid collision with both
    `sqlmodel.Session` and the `Session` SQLModel table.
    """

    def __init__(self, inner: _CommOsDoubleRatchet) -> None:
        self._inner = inner

    async def encrypt(
        self, plaintext: bytes, associated_data: bytes
    ) -> WireMessage:
        message = await self._inner.encrypt_message(plaintext, associated_data)
        return _to_wire(message)

    async def decrypt(
        self, message: WireMessage, associated_data: bytes
    ) -> bytes:
        return await self._inner.decrypt_message(_from_wire(message), associated_data)

    def serialize(self) -> bytes:
        payload: JSONObject = self._inner.json
        return json.dumps(payload).encode("utf-8")

    @classmethod
    def restore(cls, state: bytes) -> "Ratchet":
        payload = json.loads(state.decode("utf-8"))
        ratchet = _CommOsDoubleRatchet.from_json(payload, **_RATCHET_KWARGS)
        return cls(ratchet)


async def start_active(
    *,
    shared_secret: bytes,
    recipient_ratchet_pub: bytes,
    plaintext: bytes,
    associated_data: bytes,
) -> ActiveStartResult:
    """Initiator side. Returns the ratchet and the initial encrypted message."""
    inner, message = await _CommOsDoubleRatchet.encrypt_initial_message(
        shared_secret=shared_secret,
        recipient_ratchet_pub=recipient_ratchet_pub,
        message=plaintext,
        associated_data=associated_data,
        **_RATCHET_KWARGS,
    )
    return ActiveStartResult(ratchet=Ratchet(inner), initial_message=_to_wire(message))


async def start_passive(
    *,
    shared_secret: bytes,
    own_ratchet_priv: bytes,
    initial_message: WireMessage,
    associated_data: bytes,
) -> tuple[Ratchet, bytes]:
    """Responder side. Returns the ratchet and the decrypted initial plaintext."""
    inner, plaintext = await _CommOsDoubleRatchet.decrypt_initial_message(
        shared_secret=shared_secret,
        own_ratchet_priv=own_ratchet_priv,
        message=_from_wire(initial_message),
        associated_data=associated_data,
        **_RATCHET_KWARGS,
    )
    return Ratchet(inner), plaintext
