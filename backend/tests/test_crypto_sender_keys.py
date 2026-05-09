from __future__ import annotations

import pytest

from app.crypto import (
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
from app.crypto.sender_keys import MAX_FORWARD_SKIP


_AD = b"channel:general"


def _bootstrap_pair():
    sender = generate_sender_key()
    receiver = receiver_from_distribution(distribution_from_state(sender))
    return sender, receiver


def test_round_trip_simple():
    sender, receiver = _bootstrap_pair()
    ct = encrypt_group(sender, b"hola canal", _AD)
    assert decrypt_group(receiver, ct, _AD) == b"hola canal"


def test_chain_advances_in_order():
    sender, receiver = _bootstrap_pair()
    plaintexts = [f"msg #{i}".encode() for i in range(10)]
    ciphertexts = [encrypt_group(sender, p, _AD) for p in plaintexts]
    decoded = [decrypt_group(receiver, ct, _AD) for ct in ciphertexts]
    assert decoded == plaintexts
    assert receiver.next_iteration == 10


def test_out_of_order_within_window():
    sender, receiver = _bootstrap_pair()
    cts = [encrypt_group(sender, f"#{i}".encode(), _AD) for i in range(3)]
    # Receiver sees them in order 1, 0, 2.
    assert decrypt_group(receiver, cts[1], _AD) == b"#1"
    assert decrypt_group(receiver, cts[0], _AD) == b"#0"
    assert decrypt_group(receiver, cts[2], _AD) == b"#2"


def test_decrypt_with_wrong_associated_data_fails():
    sender, receiver = _bootstrap_pair()
    ct = encrypt_group(sender, b"secreto", _AD)
    with pytest.raises(GroupDecryptionFailed):
        decrypt_group(receiver, ct, b"ad_diferente")


def test_decrypt_with_tampered_signature_fails():
    sender, receiver = _bootstrap_pair()
    ct = encrypt_group(sender, b"x", _AD)
    bad = GroupCiphertext(
        distribution_id=ct.distribution_id,
        iteration=ct.iteration,
        ciphertext=ct.ciphertext,
        signature=b"\x00" * 64,
    )
    with pytest.raises(GroupAuthenticationFailed):
        decrypt_group(receiver, bad, _AD)
    # Receiver state should not advance on a failed signature.
    assert receiver.next_iteration == 0


def test_decrypt_with_tampered_ciphertext_fails():
    sender, receiver = _bootstrap_pair()
    ct = encrypt_group(sender, b"x", _AD)
    flipped = ct.ciphertext[:-1] + bytes([ct.ciphertext[-1] ^ 0x01])
    bad = GroupCiphertext(
        distribution_id=ct.distribution_id,
        iteration=ct.iteration,
        ciphertext=flipped,
        signature=ct.signature,
    )
    with pytest.raises(GroupAuthenticationFailed):
        decrypt_group(receiver, bad, _AD)


def test_distribution_id_mismatch_rejected():
    sender_a, _ = _bootstrap_pair()
    sender_b, receiver_b = _bootstrap_pair()
    ct = encrypt_group(sender_a, b"crossed", _AD)
    with pytest.raises(GroupAuthenticationFailed):
        decrypt_group(receiver_b, ct, _AD)


def test_distinct_senders_dont_interfere():
    alice = generate_sender_key()
    bob = generate_sender_key()
    receiver_alice = receiver_from_distribution(distribution_from_state(alice))
    receiver_bob = receiver_from_distribution(distribution_from_state(bob))

    ct_alice = encrypt_group(alice, b"alice 0", _AD)
    ct_bob = encrypt_group(bob, b"bob 0", _AD)

    assert decrypt_group(receiver_alice, ct_alice, _AD) == b"alice 0"
    assert decrypt_group(receiver_bob, ct_bob, _AD) == b"bob 0"


def test_too_far_forward_skip_raises():
    sender, receiver = _bootstrap_pair()

    # Force the sender to iterate well past the receiver's window.
    for _ in range(MAX_FORWARD_SKIP + 5):
        encrypt_group(sender, b"_", _AD)
    runaway = encrypt_group(sender, b"runaway", _AD)

    with pytest.raises(GroupOutOfOrder):
        decrypt_group(receiver, runaway, _AD)
    assert receiver.next_iteration == 0


def test_skipped_key_unavailable_after_eviction():
    sender, receiver = _bootstrap_pair()
    cts = [encrypt_group(sender, f"#{i}".encode(), _AD) for i in range(150)]

    # Receive the latest first; this fills 150 skipped entries which the
    # cache caps at 100, evicting the oldest.
    decrypt_group(receiver, cts[149], _AD)
    assert len(receiver.skipped_keys) == 100

    # The earliest skipped key should be gone.
    with pytest.raises(GroupKeyUnavailable):
        decrypt_group(receiver, cts[0], _AD)


def test_sender_state_round_trips_through_dict():
    sender = generate_sender_key()
    blob = serialize_sender_state(sender)
    restored = deserialize_sender_state(blob)
    assert restored.distribution_id == sender.distribution_id
    assert restored.signing_private_key == sender.signing_private_key
    assert restored.signing_public_key == sender.signing_public_key
    assert restored.chain_key == sender.chain_key
    assert restored.iteration == sender.iteration


def test_receiver_state_round_trips_through_dict():
    sender, receiver = _bootstrap_pair()
    encrypt_group(sender, b"_", _AD)
    encrypt_group(sender, b"_", _AD)
    ct = encrypt_group(sender, b"hi", _AD)
    decrypt_group(receiver, ct, _AD)

    blob = receiver.to_dict()
    restored = ReceiverState.from_dict(blob)
    assert restored.distribution_id == receiver.distribution_id
    assert restored.signing_public_key == receiver.signing_public_key
    assert restored.chain_key == receiver.chain_key
    assert restored.next_iteration == receiver.next_iteration
    assert restored.skipped_keys == receiver.skipped_keys


def test_distribution_round_trips_through_dict():
    sender = generate_sender_key()
    skd = distribution_from_state(sender)
    restored = SenderKeyDistribution.from_dict(skd.to_dict())
    assert restored == skd


def test_group_ciphertext_round_trips_through_dict():
    sender, _ = _bootstrap_pair()
    ct = encrypt_group(sender, b"hola", _AD)
    restored = GroupCiphertext.from_dict(ct.to_dict())
    assert restored == ct


def test_validation_gate_ten_messages_two_receivers():
    """ADR 0002 validation gate: 10 messages, two receivers in lockstep."""
    sender = generate_sender_key()
    skd = distribution_from_state(sender)
    bob = receiver_from_distribution(skd)
    carol = receiver_from_distribution(skd)

    for i in range(10):
        ct = encrypt_group(sender, f"broadcast #{i}".encode(), _AD)
        assert decrypt_group(bob, ct, _AD) == f"broadcast #{i}".encode()
        assert decrypt_group(carol, ct, _AD) == f"broadcast #{i}".encode()
