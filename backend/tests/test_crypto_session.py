from __future__ import annotations

import pytest

from app.crypto import (
    Ratchet,
    derive_active,
    derive_passive,
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
    start_active,
    start_passive,
)
from app.crypto.session import WireMessage
from doubleratchet import AuthenticationFailedException


async def _bootstrap_session_pair(initial_plaintext: bytes = b"hola"):
    """Run X3DH + Double Ratchet setup, return (alice_ratchet, bob_ratchet, decrypted)."""
    alice = generate_identity()
    bob = generate_identity()
    spk = generate_signed_prekey(bob.signing_private_key, key_id=1)
    opk = generate_one_time_prekeys(1)[0]

    active = derive_active(
        own_identity_private=alice.identity_private_key,
        own_identity_public=alice.identity_public_key,
        contact_identity_public=bob.identity_public_key,
        contact_signed_prekey_public=spk.public_key,
        contact_one_time_prekey_public=opk.public_key,
        contact_one_time_prekey_id=opk.key_id,
    )

    alice_start = await start_active(
        shared_secret=active.shared_secret,
        recipient_ratchet_pub=spk.public_key,
        plaintext=initial_plaintext,
        associated_data=active.associated_data,
    )

    bob_secret = derive_passive(
        own_identity_private=bob.identity_private_key,
        own_signed_prekey_private=spk.private_key,
        own_one_time_prekey_private=opk.private_key,
        contact_identity_public=alice.identity_public_key,
        contact_ephemeral_public=active.ephemeral_public_key,
    )
    bob_associated = alice.identity_public_key + bob.identity_public_key

    bob_ratchet, decrypted = await start_passive(
        shared_secret=bob_secret,
        own_ratchet_priv=spk.private_key,
        initial_message=alice_start.initial_message,
        associated_data=bob_associated,
    )

    return alice_start.ratchet, bob_ratchet, decrypted, bob_associated, active.associated_data


async def test_initial_message_round_trip():
    _, _, plaintext, _, _ = await _bootstrap_session_pair(b"primer mensaje")
    assert plaintext == b"primer mensaje"


async def test_alice_then_bob_round_trip():
    alice, bob, _, bob_ad, alice_ad = await _bootstrap_session_pair(b"ping")

    alice_2 = await alice.encrypt(b"hola bob", alice_ad)
    decoded = await bob.decrypt(alice_2, bob_ad)
    assert decoded == b"hola bob"

    bob_reply = await bob.encrypt(b"hola alice", bob_ad)
    decoded = await alice.decrypt(bob_reply, alice_ad)
    assert decoded == b"hola alice"


async def test_validation_gate_ten_by_ten():
    """ADR 0001 validation gate: ten messages each way, interleaved."""
    alice, bob, _, bob_ad, alice_ad = await _bootstrap_session_pair(b"start")

    for i in range(10):
        a_msg = f"alice -> bob #{i}".encode()
        ciphertext = await alice.encrypt(a_msg, alice_ad)
        assert await bob.decrypt(ciphertext, bob_ad) == a_msg

        b_msg = f"bob -> alice #{i}".encode()
        ciphertext = await bob.encrypt(b_msg, bob_ad)
        assert await alice.decrypt(ciphertext, alice_ad) == b_msg


async def test_out_of_order_within_chain():
    alice, bob, _, bob_ad, alice_ad = await _bootstrap_session_pair(b"start")

    msgs = [
        await alice.encrypt(f"#{i}".encode(), alice_ad) for i in range(3)
    ]
    # Bob receives them out of order: 1, 0, 2
    assert await bob.decrypt(msgs[1], bob_ad) == b"#1"
    assert await bob.decrypt(msgs[0], bob_ad) == b"#0"
    assert await bob.decrypt(msgs[2], bob_ad) == b"#2"


async def test_state_serialize_restore_continues_chain():
    alice, bob, _, bob_ad, alice_ad = await _bootstrap_session_pair(b"start")

    blob = alice.serialize()
    alice_restored = Ratchet.restore(blob)

    a_msg = await alice_restored.encrypt(b"after restore", alice_ad)
    assert await bob.decrypt(a_msg, bob_ad) == b"after restore"


async def test_wrong_associated_data_fails():
    alice, bob, _, bob_ad, alice_ad = await _bootstrap_session_pair(b"start")
    ciphertext = await alice.encrypt(b"secret", alice_ad)
    with pytest.raises(AuthenticationFailedException):
        await bob.decrypt(ciphertext, b"tampered associated data")


async def test_wrong_recipient_cannot_decrypt():
    alice, _bob, _, _bob_ad, alice_ad = await _bootstrap_session_pair(b"start")
    # Build an unrelated session pair; eve is not in the conversation.
    eve_alice, eve_bob, _, eve_bob_ad, _ = await _bootstrap_session_pair(b"unrelated")

    ciphertext = await alice.encrypt(b"private", alice_ad)
    with pytest.raises(AuthenticationFailedException):
        await eve_bob.decrypt(ciphertext, eve_bob_ad)
