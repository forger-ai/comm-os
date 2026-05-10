"""CommOs cryptographic module.

Owns all key material and protocol state. Other modules treat this as an
opaque service and never inspect raw bytes.
"""

from app.crypto.blobs import (
    BlobAuthenticationFailed,
    EncryptedBlob,
    decrypt_blob,
    encrypt_blob,
)
from app.crypto.identity import (
    GeneratedIdentity,
    derive_identity_from_seed,
    generate_identity,
)
from app.crypto.recovery import (
    PHRASE_WORDS,
    SEED_BYTES,
    phrase_from_seed,
    seed_from_phrase,
)
from app.crypto.prekeys import (
    PreKeyMaterial,
    SignedPreKeyMaterial,
    generate_one_time_prekeys,
    generate_signed_prekey,
)
from app.crypto.sender_keys import (
    GroupAuthenticationFailed,
    GroupCiphertext,
    GroupDecryptionFailed,
    GroupKeyUnavailable,
    GroupOutOfOrder,
    ReceiverState,
    SenderKeyDistribution,
    SenderKeyState,
    decrypt_group,
    deserialize_sender_state,
    distribution_from_state,
    encrypt_group,
    generate_sender_key,
    receiver_from_distribution,
    serialize_sender_state,
)
from app.crypto.session import (
    ActiveStartResult,
    Ratchet,
    WireMessage,
    start_active,
    start_passive,
)
from app.crypto.backup import (
    BackupCorrupt,
    decrypt_backup,
    derive_backup_key,
    encrypt_backup,
)
from app.crypto.safety import (
    SafetyNumber,
    compute_safety_number,
)
from app.crypto.x3dh import (
    X3DHActiveResult,
    derive_active,
    derive_passive,
    passive_associated_data,
)

__all__ = [
    "ActiveStartResult",
    "BackupCorrupt",
    "BlobAuthenticationFailed",
    "EncryptedBlob",
    "GeneratedIdentity",
    "GroupAuthenticationFailed",
    "GroupCiphertext",
    "GroupDecryptionFailed",
    "GroupKeyUnavailable",
    "GroupOutOfOrder",
    "PHRASE_WORDS",
    "PreKeyMaterial",
    "Ratchet",
    "ReceiverState",
    "SEED_BYTES",
    "SafetyNumber",
    "SenderKeyDistribution",
    "SenderKeyState",
    "SignedPreKeyMaterial",
    "WireMessage",
    "X3DHActiveResult",
    "compute_safety_number",
    "decrypt_backup",
    "decrypt_blob",
    "decrypt_group",
    "derive_active",
    "derive_backup_key",
    "derive_identity_from_seed",
    "derive_passive",
    "deserialize_sender_state",
    "distribution_from_state",
    "encrypt_backup",
    "encrypt_blob",
    "encrypt_group",
    "generate_identity",
    "generate_one_time_prekeys",
    "generate_sender_key",
    "generate_signed_prekey",
    "passive_associated_data",
    "phrase_from_seed",
    "receiver_from_distribution",
    "seed_from_phrase",
    "serialize_sender_state",
    "start_active",
    "start_passive",
]
