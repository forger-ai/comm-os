"""Channel multi-device sync (Fase D).

When alice sends a channel message:
- Her own siblings get the SKDM + ciphertext via the same per-device
  fan-out as peers (so they can decrypt subsequent messages too).
- Sibling-side, the receive dispatcher persists the resulting
  ChannelMessage with `direction="outgoing"` because the sender_username
  matches the local identity.
"""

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
    generate_sender_key,
    generate_signed_prekey,
    start_active,
)


def _init(client, username="alice_t", display_name="Alice T"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": display_name},
    )


def _build_bundle(username: str, *, device_id: int):
    identity = generate_identity()
    spk = generate_signed_prekey(identity.signing_private_key, key_id=1)
    opk = generate_one_time_prekeys(1)[0]
    bundle = relay_client.FetchedBundle(
        username=username,
        device_id=device_id,
        display_name=f"{username} display",
        registration_id=identity.registration_id,
        identity_public_key=identity.identity_public_key,
        signing_public_key=identity.signing_public_key,
        signed_prekey=relay_client.FetchedSignedPreKey(
            key_id=spk.key_id,
            public_key=spk.public_key,
            signature=spk.signature,
        ),
        one_time_prekey=relay_client.FetchedOneTimePreKey(
            key_id=opk.key_id, public_key=opk.public_key
        ),
    )
    return identity, bundle


def _add_bob(client, mock_relay):
    bob_identity, bob_bundle = _build_bundle("bob_t", device_id=1)

    def per_username(u):
        return [bob_bundle] if u == "bob_t" else []

    mock_relay.fetch_bundles_handler.side_effect = per_username
    mock_relay.fetch_bundle_handler.side_effect = lambda u: bob_bundle
    response = client.post("/api/contacts", json={"username": "bob_t"})
    assert response.status_code == 201
    return bob_identity, bob_bundle


def test_channel_send_fans_out_to_own_siblings(client, mock_relay):
    """Alice@d1 sending in a channel ships SKDM + ciphertext to alice@d2 too."""
    _init(client)
    bob_identity, bob_bundle = _add_bob(client, mock_relay)

    # Pretend alice has a sibling laptop at device_id=2.
    sibling_identity, sibling_bundle = _build_bundle("alice_t", device_id=2)
    by = {("bob_t", 1): bob_bundle, ("alice_t", 2): sibling_bundle}

    def per_username(u):
        if u == "bob_t":
            return [bob_bundle]
        if u == "alice_t":
            return [sibling_bundle]
        return []

    mock_relay.fetch_bundles_handler.side_effect = per_username
    mock_relay.fetch_bundle_handler.side_effect = lambda u: by[(u, 1)]

    import app.routers.conversations as _conv

    def fake_fetch_bundle(u, device_id=relay_client.DEFAULT_DEVICE_ID):
        mock_relay.fetch_bundle_calls.append(
            {"username": u, "device_id": device_id}
        )
        return by[(u, device_id)]

    _conv.relay_fetch_bundle = fake_fetch_bundle

    workspace = client.post("/api/workspaces", json={"name": "Pyme"}).json()
    client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels",
        json={"name": "general"},
    ).json()
    client.post(
        f"/api/channels/{channel['id']}/members",
        json={"username": "bob_t"},
    )

    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "hola desde el desktop"},
    )
    assert response.status_code == 201, response.text
    summary = response.json()
    # Both bob and alice (sibling) get an SKDM and a ciphertext.
    assert sorted(summary["delivered_to"]) == ["alice_t", "bob_t"]
    assert sorted(summary["skdm_sent_to"]) == ["alice_t", "bob_t"]

    # Wire-level: 4 envelopes (SKDM + ciphertext × bob + sibling).
    targets = sorted(
        (call["to_username"], call["to_device_id"])
        for call in mock_relay.post_message_calls
    )
    assert targets == [
        ("alice_t", 2),
        ("alice_t", 2),
        ("bob_t", 1),
        ("bob_t", 1),
    ]


def test_channel_message_from_own_sibling_persists_as_outgoing(
    client, mock_relay
):
    """Receiving an SKDM + channel ciphertext from a sibling lands as outgoing.

    Plays the role of: alice@d2 (this install) pulls and sees alice@d1's
    channel send. Local history must show direction=outgoing so the
    user's own-authored content is consistent across devices.
    """
    # We are alice@d2 here. The sibling is alice@d1 sending to a channel.
    _init(client, username="alice_t")
    me_bundle = client.get("/api/identity/bundle").json()
    me_id_pub = bytes.fromhex(me_bundle["identity_public_key"])
    me_spk_pub = bytes.fromhex(me_bundle["signed_prekey"]["public_key"])
    me_opk = me_bundle["one_time_prekeys"][0]
    me_opk_pub = bytes.fromhex(me_opk["public_key"])
    me_opk_id = me_opk["key_id"]

    # The sibling has its own ratchet identity material (fresh per device).
    sibling = generate_identity()
    sender_state = generate_sender_key()

    # 1) SKDM envelope (initial X3DH from sibling -> me).
    skdm_payload = {
        "kind": "skdm",
        "workspace_id": "ws-d-1",
        "workspace_name": "Pyme",
        "workspace_owner_username": "alice_t",  # I am the owner
        "channel_id": "ch-d-1",
        "channel_name": "general",
        "distribution": distribution_from_state(sender_state).to_dict(),
    }
    active = derive_active(
        own_identity_private=sibling.identity_private_key,
        own_identity_public=sibling.identity_public_key,
        contact_identity_public=me_id_pub,
        contact_signed_prekey_public=me_spk_pub,
        contact_one_time_prekey_public=me_opk_pub,
        contact_one_time_prekey_id=me_opk_id,
    )
    associated_data_1to1 = sibling.identity_public_key + me_id_pub

    async def _build_initial():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=me_spk_pub,
            plaintext=json.dumps(skdm_payload).encode("utf-8"),
            associated_data=associated_data_1to1,
        )

    started = asyncio.run(_build_initial())
    initial_wire = started.initial_message
    sibling_ratchet = started.ratchet
    skdm_envelope = {
        "version": 1,
        "x3dh": {
            "identity_public_key": sibling.identity_public_key.hex(),
            "ephemeral_public_key": active.ephemeral_public_key.hex(),
            "used_one_time_prekey_id": active.used_one_time_prekey_id,
        },
        "ratchet": {
            "ratchet_pub": initial_wire.ratchet_pub.hex(),
            "previous_sending_chain_length": initial_wire.previous_sending_chain_length,
            "sending_chain_length": initial_wire.sending_chain_length,
            "ciphertext_b64": base64.b64encode(initial_wire.ciphertext).decode(
                "ascii"
            ),
        },
    }

    # 2) Channel ciphertext envelope (subsequent ratchet step).
    channel_associated_data = b"channel:ch-d-1:alice_t"
    inner = json.dumps(
        {"body": "lo escribí en el desktop", "attachments": []}
    ).encode("utf-8")
    ciphertext = encrypt_group(sender_state, inner, channel_associated_data)
    channel_payload = {
        "kind": "channel_message",
        "channel_id": "ch-d-1",
        "ciphertext": ciphertext.to_dict(),
    }

    async def _build_subsequent():
        return await sibling_ratchet.encrypt(
            json.dumps(channel_payload).encode("utf-8"),
            associated_data_1to1,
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
            from_device_id=1,
            received_at=datetime.now(timezone.utc),
            envelope=skdm_envelope,
        ),
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            from_device_id=1,
            received_at=datetime.now(timezone.utc),
            envelope=subsequent_envelope,
        ),
    ]

    response = client.post("/api/conversations/pull")
    assert response.status_code == 200
    assert response.json() == {"decrypted": 2, "skipped": 0, "reasons": []}

    # The channel message is anchored under direction=outgoing because
    # the sender_username matches our own identity.
    history = client.get("/api/channels/ch-d-1/messages").json()
    assert len(history) == 1
    assert history[0]["direction"] == "outgoing"
    assert history[0]["sender_username"] == "alice_t"
    assert history[0]["body"] == "lo escribí en el desktop"


def test_channel_send_without_siblings_does_not_change_distributed_to(
    client, mock_relay
):
    """Without siblings, distributed_to keeps only peer tokens."""
    _init(client)
    _add_bob(client, mock_relay)

    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels",
        json={"name": "general"},
    ).json()
    client.post(
        f"/api/channels/{channel['id']}/members",
        json={"username": "bob_t"},
    )

    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "solo bob"},
    )
    assert response.status_code == 201

    from app.database import engine
    from app.models import MyChannelKey
    from sqlmodel import Session, select

    with Session(engine) as s:
        row = s.exec(
            select(MyChannelKey).where(MyChannelKey.channel_id == channel["id"])
        ).first()
        assert row is not None
        distributed = json.loads(row.distributed_to_json.decode("utf-8"))
        assert distributed == ["bob_t:1"]
