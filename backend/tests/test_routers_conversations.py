from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone

from app import relay_client
from app.crypto import (
    derive_active,
    generate_identity,
    start_active,
)


def _init(client, username="alice_t", display_name="Alice T"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": display_name},
    )


def _add_contact(client, username, mock_relay):
    bob = generate_identity()
    from app.crypto import generate_one_time_prekeys, generate_signed_prekey

    spk = generate_signed_prekey(bob.signing_private_key, key_id=1)
    opk = generate_one_time_prekeys(1)[0]
    mock_relay.fetch_bundle_handler.return_value = relay_client.FetchedBundle(
        username=username,
        display_name=f"{username} display",
        registration_id=bob.registration_id,
        identity_public_key=bob.identity_public_key,
        signing_public_key=bob.signing_public_key,
        signed_prekey=relay_client.FetchedSignedPreKey(
            key_id=spk.key_id,
            public_key=spk.public_key,
            signature=spk.signature,
        ),
        one_time_prekey=relay_client.FetchedOneTimePreKey(
            key_id=opk.key_id, public_key=opk.public_key
        ),
    )
    response = client.post("/api/contacts", json={"username": username})
    assert response.status_code == 201, response.text
    return bob, spk, opk


def test_list_messages_404_when_no_contact(client):
    response = client.get("/api/conversations/ghost_t/messages")
    assert response.status_code == 404


def test_send_message_404_when_no_contact(client, mock_relay):
    _init(client)
    response = client.post(
        "/api/conversations/ghost_t/messages",
        json={"body": "hola"},
    )
    assert response.status_code == 404


def test_send_first_message_calls_relay_with_x3dh_envelope(client, mock_relay):
    _init(client, "alice_t")
    _add_contact(client, "bob_t", mock_relay)

    # The send flow refetches the bundle for X3DH; reuse the mock.
    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "primer mensaje"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["direction"] == "outgoing"
    assert body["body"] == "primer mensaje"

    # Relay was queried via fetch_bundles for bob (during contact add)
    # and again for alice (the self-fan-out sibling discovery in send),
    # plus a single fetch_bundle for the bob X3DH bootstrap.
    assert mock_relay.fetch_bundles_calls == ["bob_t", "alice_t"]
    assert [c["username"] for c in mock_relay.fetch_bundle_calls] == ["bob_t"]
    assert mock_relay.fetch_bundle_calls[0]["device_id"] == 1
    assert len(mock_relay.post_message_calls) == 1
    envelope = mock_relay.post_message_calls[0]["envelope"]
    assert envelope["version"] == 1
    assert "x3dh" in envelope
    assert "ratchet" in envelope
    assert envelope["x3dh"]["used_one_time_prekey_id"] == 1


def test_send_subsequent_message_omits_x3dh(client, mock_relay):
    _init(client, "alice_t")
    _add_contact(client, "bob_t", mock_relay)
    client.post("/api/conversations/bob_t/messages", json={"body": "uno"})

    response = client.post(
        "/api/conversations/bob_t/messages", json={"body": "dos"}
    )
    assert response.status_code == 201
    assert len(mock_relay.post_message_calls) == 2
    second_envelope = mock_relay.post_message_calls[1]["envelope"]
    assert "x3dh" not in second_envelope
    assert "ratchet" in second_envelope


def test_send_503_on_relay_unavailable(client, mock_relay):
    _init(client, "alice_t")
    _add_contact(client, "bob_t", mock_relay)
    mock_relay.post_message_handler.side_effect = relay_client.RelayUnavailable(
        "down"
    )
    response = client.post(
        "/api/conversations/bob_t/messages", json={"body": "hola"}
    )
    assert response.status_code == 503


def test_pull_with_empty_returns_zero_decrypted(client, mock_relay):
    _init(client)
    response = client.post("/api/conversations/pull")
    assert response.status_code == 200
    assert response.json() == {"decrypted": 0, "skipped": 0, "reasons": []}
    assert mock_relay.pull_calls == ["alice_t"]


def test_pull_initial_message_decrypts_and_creates_contact(client, mock_relay):
    """Bob's TestClient pulls a real X3DH+DR envelope crafted by an alice helper."""
    _init(client, "bob_t")
    bob_bundle = client.get("/api/identity/bundle").json()

    alice = generate_identity()

    # Alice runs X3DH active against bob's published bundle.
    bob_id_pub = bytes.fromhex(bob_bundle["identity_public_key"])
    bob_spk_pub = bytes.fromhex(bob_bundle["signed_prekey"]["public_key"])
    bob_opk = bob_bundle["one_time_prekeys"][0]
    bob_opk_pub = bytes.fromhex(bob_opk["public_key"])
    bob_opk_id = bob_opk["key_id"]

    active = derive_active(
        own_identity_private=alice.identity_private_key,
        own_identity_public=alice.identity_public_key,
        contact_identity_public=bob_id_pub,
        contact_signed_prekey_public=bob_spk_pub,
        contact_one_time_prekey_public=bob_opk_pub,
        contact_one_time_prekey_id=bob_opk_id,
    )

    associated_data = alice.identity_public_key + bob_id_pub
    plaintext = b"hola bob, soy alice externamente"

    async def _build_initial():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=bob_spk_pub,
            plaintext=plaintext,
            associated_data=associated_data,
        )

    started = asyncio.run(_build_initial())
    wire = started.initial_message
    envelope = {
        "version": 1,
        "x3dh": {
            "identity_public_key": alice.identity_public_key.hex(),
            "ephemeral_public_key": active.ephemeral_public_key.hex(),
            "used_one_time_prekey_id": active.used_one_time_prekey_id,
        },
        "ratchet": {
            "ratchet_pub": wire.ratchet_pub.hex(),
            "previous_sending_chain_length": wire.previous_sending_chain_length,
            "sending_chain_length": wire.sending_chain_length,
            "ciphertext_b64": base64.b64encode(wire.ciphertext).decode("ascii"),
        },
    }

    mock_relay.pull_handler.return_value = [
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    response = client.post("/api/conversations/pull")
    assert response.status_code == 200
    summary = response.json()
    assert summary == {"decrypted": 1, "skipped": 0, "reasons": []}

    contacts = client.get("/api/contacts").json()
    assert len(contacts) == 1
    assert contacts[0]["username"] == "alice_t"
    assert contacts[0]["identity_public_key"] == alice.identity_public_key.hex()

    history = client.get("/api/conversations/alice_t/messages").json()
    assert len(history) == 1
    assert history[0]["direction"] == "incoming"
    assert history[0]["body"] == "hola bob, soy alice externamente"


def test_pull_skips_envelope_with_unknown_opk(client, mock_relay):
    """An envelope referencing an OPK we never generated is dropped, not 500."""
    _init(client, "bob_t")
    bob_bundle = client.get("/api/identity/bundle").json()
    alice = generate_identity()
    bob_id_pub = bytes.fromhex(bob_bundle["identity_public_key"])
    bob_spk_pub = bytes.fromhex(bob_bundle["signed_prekey"]["public_key"])

    active = derive_active(
        own_identity_private=alice.identity_private_key,
        own_identity_public=alice.identity_public_key,
        contact_identity_public=bob_id_pub,
        contact_signed_prekey_public=bob_spk_pub,
    )

    async def _build():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=bob_spk_pub,
            plaintext=b"_",
            associated_data=alice.identity_public_key + bob_id_pub,
        )

    started = asyncio.run(_build())
    wire = started.initial_message
    envelope = {
        "version": 1,
        "x3dh": {
            "identity_public_key": alice.identity_public_key.hex(),
            "ephemeral_public_key": active.ephemeral_public_key.hex(),
            # Force a non-existent OPK id; bob never generated key 9999.
            "used_one_time_prekey_id": 9999,
        },
        "ratchet": {
            "ratchet_pub": wire.ratchet_pub.hex(),
            "previous_sending_chain_length": wire.previous_sending_chain_length,
            "sending_chain_length": wire.sending_chain_length,
            "ciphertext_b64": base64.b64encode(wire.ciphertext).decode("ascii"),
        },
    }
    mock_relay.pull_handler.return_value = [
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    response = client.post("/api/conversations/pull")
    assert response.status_code == 200
    summary = response.json()
    assert summary["decrypted"] == 0
    assert summary["skipped"] == 1
    assert any("opk_unavailable" in r for r in summary["reasons"])


def test_pull_skips_subsequent_message_without_session(client, mock_relay):
    _init(client, "bob_t")

    # Forge a "subsequent" envelope from a sender bob has never seen.
    fake_envelope = {
        "version": 1,
        "ratchet": {
            "ratchet_pub": "00" * 32,
            "previous_sending_chain_length": 0,
            "sending_chain_length": 0,
            "ciphertext_b64": "",
        },
    }
    mock_relay.pull_handler.return_value = [
        relay_client.PendingRelayMessage(
            from_username="stranger_t",
            received_at=datetime.now(timezone.utc),
            envelope=fake_envelope,
        )
    ]
    response = client.post("/api/conversations/pull")
    summary = response.json()
    assert summary["decrypted"] == 0
    assert summary["skipped"] == 1
    assert summary["reasons"] == ["unknown_sender:stranger_t"]
