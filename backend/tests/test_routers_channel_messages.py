from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime, timezone

from app import relay_client
from app.crypto import (
    derive_active,
    distribution_from_state,
    encrypt_group,
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
    generate_sender_key,
    start_active,
)


def _init_alice(client):
    return client.post(
        "/api/identity/init",
        json={"username": "alice_t", "display_name": "Alice T"},
    )


def _init_bob(client):
    return client.post(
        "/api/identity/init",
        json={"username": "bob_t", "display_name": "Bob T"},
    )


def _add_bob_as_contact(client, mock_relay):
    bob = generate_identity()
    spk = generate_signed_prekey(bob.signing_private_key, key_id=1)
    opk = generate_one_time_prekeys(1)[0]
    mock_relay.fetch_bundle_handler.return_value = relay_client.FetchedBundle(
        username="bob_t",
        display_name="Bob T",
        registration_id=bob.registration_id,
        identity_public_key=bob.identity_public_key,
        signing_public_key=bob.signing_public_key,
        signed_prekey=relay_client.FetchedSignedPreKey(
            key_id=spk.key_id, public_key=spk.public_key, signature=spk.signature
        ),
        one_time_prekey=relay_client.FetchedOneTimePreKey(
            key_id=opk.key_id, public_key=opk.public_key
        ),
    )
    response = client.post("/api/contacts", json={"username": "bob_t"})
    assert response.status_code == 201, response.text
    return bob, spk, opk


def _make_workspace_with_channel(client, mock_relay, *, with_bob: bool):
    """Returns (workspace_id, channel_id)."""
    workspace = client.post("/api/workspaces", json={"name": "Pyme SA"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()
    if with_bob:
        _add_bob_as_contact(client, mock_relay)
        client.post(
            f"/api/workspaces/{workspace['id']}/members",
            json={"username": "bob_t"},
        )
        client.post(
            f"/api/channels/{channel['id']}/members",
            json={"username": "bob_t"},
        )
    return workspace["id"], channel["id"]


# ── Send-side tests ─────────────────────────────────────────────────────────


def test_send_channel_message_404_when_unknown_channel(client, mock_relay):
    _init_alice(client)
    response = client.post(
        "/api/channels/nonexistent/messages", json={"body": "hola"}
    )
    assert response.status_code == 404


def test_send_channel_message_403_when_not_member(client, mock_relay):
    _init_alice(client)
    workspace, channel = _make_workspace_with_channel(
        client, mock_relay, with_bob=False
    )
    # Strip alice from the channel members to simulate a non-member.
    from app.database import engine
    from app.models import ChannelMember
    from sqlmodel import Session as DbSession, delete

    with DbSession(engine) as s:
        s.execute(delete(ChannelMember).where(ChannelMember.channel_id == channel))
        s.commit()
    response = client.post(
        f"/api/channels/{channel}/messages", json={"body": "hola"}
    )
    assert response.status_code == 403


def test_send_channel_message_alone_persists_history(client, mock_relay):
    _init_alice(client)
    _, channel = _make_workspace_with_channel(client, mock_relay, with_bob=False)
    response = client.post(
        f"/api/channels/{channel}/messages", json={"body": "solo en el canal"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["message"]["body"] == "solo en el canal"
    assert body["message"]["direction"] == "outgoing"
    assert body["delivered_to"] == []
    assert body["skdm_sent_to"] == []
    # No relay calls because no peers.
    assert mock_relay.post_message_calls == []

    history = client.get(f"/api/channels/{channel}/messages").json()
    assert len(history) == 1
    assert history[0]["body"] == "solo en el canal"


def test_send_channel_message_with_peer_emits_skdm_then_ciphertext(
    client, mock_relay
):
    _init_alice(client)
    _, channel = _make_workspace_with_channel(client, mock_relay, with_bob=True)

    response = client.post(
        f"/api/channels/{channel}/messages", json={"body": "hola canal"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["delivered_to"] == ["bob_t"]
    assert body["skdm_sent_to"] == ["bob_t"]

    # Two outgoing 1:1 envelopes: SKDM + channel_message, both to bob.
    assert len(mock_relay.post_message_calls) == 2
    for call in mock_relay.post_message_calls:
        assert call["to_username"] == "bob_t"
    # Inner JSON inside the envelope is encrypted at the 1:1 layer; we can't
    # parse plaintext from outside without alice's session. The kind itself
    # is recorded inside the encrypted body, not in the relay envelope.


def test_send_channel_subsequent_does_not_repeat_skdm(client, mock_relay):
    _init_alice(client)
    _, channel = _make_workspace_with_channel(client, mock_relay, with_bob=True)

    # First send: SKDM + ciphertext = 2 envelopes.
    client.post(
        f"/api/channels/{channel}/messages", json={"body": "uno"}
    )
    assert len(mock_relay.post_message_calls) == 2

    # Second send: only ciphertext = 1 additional envelope.
    second = client.post(
        f"/api/channels/{channel}/messages", json={"body": "dos"}
    )
    assert second.status_code == 201
    body = second.json()
    assert body["skdm_sent_to"] == []
    assert len(mock_relay.post_message_calls) == 3


# ── Receive-side tests ──────────────────────────────────────────────────────


def _build_initial_one_to_one_envelope(
    *, alice_identity, bob_bundle_dict, plaintext: bytes
):
    """Run X3DH active + start_active so we can inject a 1:1 envelope on bob's pull."""
    bob_id_pub = bytes.fromhex(bob_bundle_dict["identity_public_key"])
    bob_spk_pub = bytes.fromhex(bob_bundle_dict["signed_prekey"]["public_key"])
    bob_opk = bob_bundle_dict["one_time_prekeys"][0]
    bob_opk_pub = bytes.fromhex(bob_opk["public_key"])
    bob_opk_id = bob_opk["key_id"]

    active = derive_active(
        own_identity_private=alice_identity.identity_private_key,
        own_identity_public=alice_identity.identity_public_key,
        contact_identity_public=bob_id_pub,
        contact_signed_prekey_public=bob_spk_pub,
        contact_one_time_prekey_public=bob_opk_pub,
        contact_one_time_prekey_id=bob_opk_id,
    )

    async def _build():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=bob_spk_pub,
            plaintext=plaintext,
            associated_data=alice_identity.identity_public_key + bob_id_pub,
        )

    started = asyncio.run(_build())
    wire = started.initial_message
    envelope = {
        "version": 1,
        "x3dh": {
            "identity_public_key": alice_identity.identity_public_key.hex(),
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
    return envelope, started.ratchet, alice_identity.identity_public_key + bob_id_pub


def test_pull_skdm_creates_workspace_channel_and_peer_key(client, mock_relay):
    """An SKDM payload arriving 1:1 auto-creates workspace + channel + members."""
    _init_bob(client)
    bob_bundle = client.get("/api/identity/bundle").json()

    alice = generate_identity()
    sender_state = generate_sender_key()

    skdm_payload = {
        "kind": "skdm",
        "workspace_id": "ws-test-1",
        "workspace_name": "Pyme SA",
        "workspace_owner_username": "alice_t",
        "channel_id": "ch-test-1",
        "channel_name": "general",
        "distribution": distribution_from_state(sender_state).to_dict(),
    }
    payload_bytes = json.dumps(skdm_payload).encode("utf-8")
    envelope, _ratchet, _ad = _build_initial_one_to_one_envelope(
        alice_identity=alice,
        bob_bundle_dict=bob_bundle,
        plaintext=payload_bytes,
    )

    mock_relay.pull_handler.return_value = [
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    response = client.post("/api/conversations/pull")
    assert response.status_code == 200
    assert response.json() == {"decrypted": 1, "skipped": 0, "reasons": []}

    # Workspace + channel auto-created.
    workspaces = client.get("/api/workspaces").json()
    assert len(workspaces) == 1
    assert workspaces[0]["id"] == "ws-test-1"
    assert workspaces[0]["owner_username"] == "alice_t"
    assert workspaces[0]["role"] == "member"

    channels = client.get(
        f"/api/workspaces/ws-test-1/channels"
    ).json()
    assert [c["id"] for c in channels] == ["ch-test-1"]

    members = client.get(
        f"/api/workspaces/ws-test-1/members"
    ).json()
    assert sorted(m["username"] for m in members) == ["alice_t", "bob_t"]
    assert {m["username"]: m["role"] for m in members}["alice_t"] == "owner"


def test_pull_skdm_then_channel_message_decrypts(client, mock_relay):
    """Full receive flow: SKDM bootstraps the peer key, then channel message decrypts."""
    _init_bob(client)
    bob_bundle = client.get("/api/identity/bundle").json()

    alice = generate_identity()
    sender_state = generate_sender_key()

    # 1) Build SKDM envelope (initial 1:1).
    skdm_payload = {
        "kind": "skdm",
        "workspace_id": "ws-2",
        "workspace_name": "Pyme",
        "workspace_owner_username": "alice_t",
        "channel_id": "ch-2",
        "channel_name": "general",
        "distribution": distribution_from_state(sender_state).to_dict(),
    }
    skdm_envelope, alice_ratchet, alice_ad = _build_initial_one_to_one_envelope(
        alice_identity=alice,
        bob_bundle_dict=bob_bundle,
        plaintext=json.dumps(skdm_payload).encode("utf-8"),
    )

    # 2) Encrypt the channel message with alice's sender key.
    associated_data = f"channel:ch-2:alice_t".encode("utf-8")
    ciphertext = encrypt_group(
        sender_state, b"hola canal cifrado", associated_data
    )
    channel_payload = {
        "kind": "channel_message",
        "channel_id": "ch-2",
        "ciphertext": ciphertext.to_dict(),
    }

    # 3) Build the subsequent 1:1 envelope carrying the channel message.
    async def _build_subsequent():
        return await alice_ratchet.encrypt(
            json.dumps(channel_payload).encode("utf-8"),
            alice_ad,
        )

    subsequent_wire = asyncio.run(_build_subsequent())
    subsequent_envelope = {
        "version": 1,
        "ratchet": {
            "ratchet_pub": subsequent_wire.ratchet_pub.hex(),
            "previous_sending_chain_length": subsequent_wire.previous_sending_chain_length,
            "sending_chain_length": subsequent_wire.sending_chain_length,
            "ciphertext_b64": base64.b64encode(subsequent_wire.ciphertext).decode(
                "ascii"
            ),
        },
    }

    mock_relay.pull_handler.return_value = [
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            received_at=datetime.now(timezone.utc),
            envelope=skdm_envelope,
        ),
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            received_at=datetime.now(timezone.utc),
            envelope=subsequent_envelope,
        ),
    ]

    response = client.post("/api/conversations/pull")
    assert response.status_code == 200
    assert response.json() == {"decrypted": 2, "skipped": 0, "reasons": []}

    history = client.get("/api/channels/ch-2/messages").json()
    assert len(history) == 1
    assert history[0]["direction"] == "incoming"
    assert history[0]["body"] == "hola canal cifrado"
    assert history[0]["sender_username"] == "alice_t"


def test_pull_channel_message_without_peer_key_is_skipped(client, mock_relay):
    _init_bob(client)
    bob_bundle = client.get("/api/identity/bundle").json()

    alice = generate_identity()
    sender_state = generate_sender_key()
    # Pre-create channel locally so the dispatcher reaches the peer-key
    # lookup rather than rejecting on unknown_channel.
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels",
        json={"name": "general"},
    ).json()

    associated_data = f"channel:{channel['id']}:alice_t".encode("utf-8")
    ciphertext = encrypt_group(sender_state, b"x", associated_data)
    channel_payload = {
        "kind": "channel_message",
        "channel_id": channel["id"],
        "ciphertext": ciphertext.to_dict(),
    }

    envelope, _ratchet, _ad = _build_initial_one_to_one_envelope(
        alice_identity=alice,
        bob_bundle_dict=bob_bundle,
        plaintext=json.dumps(channel_payload).encode("utf-8"),
    )
    mock_relay.pull_handler.return_value = [
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    response = client.post("/api/conversations/pull")
    summary = response.json()
    assert summary["decrypted"] == 0
    assert summary["skipped"] == 1
    assert any("missing_sender_key" in r for r in summary["reasons"])


# ── Backward-compat regression for plain user-message JSON wrapper ────────


def test_send_user_message_via_json_wrapper(client, mock_relay):
    """The 1:1 user-message path still works after the JSON wrapper change."""
    _init_alice(client)
    _add_bob_as_contact(client, mock_relay)

    response = client.post(
        "/api/conversations/bob_t/messages", json={"body": "hola privado"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["body"] == "hola privado"
    assert body["direction"] == "outgoing"
    # Two relay calls: contact-add fetch_bundle, then send fetch_bundle + post.
    assert len(mock_relay.post_message_calls) == 1
