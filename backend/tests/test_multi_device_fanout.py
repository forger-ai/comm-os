"""Multi-device fan-out behavior (Fase B).

When a peer has more than one device, every send must encrypt and ship
a separate envelope to each device. add_contact() persists one Contact
row per device; send_message() and channel send iterate over them.
"""

from __future__ import annotations

import json

from app import relay_client
from app.crypto import (
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
)


def _init(client, username="alice_t", display_name="Alice T"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": display_name},
    )


def _build_device_bundle(username: str, *, device_id: int):
    """Return a `relay_client.FetchedBundle` for a peer device."""
    identity = generate_identity()
    spk = generate_signed_prekey(identity.signing_private_key, key_id=1)
    opk = generate_one_time_prekeys(1)[0]
    return relay_client.FetchedBundle(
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


def _add_two_device_contact(client, mock_relay, username="bob_t"):
    """Persist `username` as a contact with two registered devices."""
    bundle_d1 = _build_device_bundle(username, device_id=1)
    bundle_d2 = _build_device_bundle(username, device_id=2)
    mock_relay.fetch_bundles_handler.side_effect = None
    mock_relay.fetch_bundles_handler.return_value = [bundle_d1, bundle_d2]
    # During send the fan-out also fetches each device's bundle.
    by_device = {1: bundle_d1, 2: bundle_d2}

    def per_device(username, device_id=relay_client.DEFAULT_DEVICE_ID):
        # `fake_fetch_bundle` records the call and forwards to handler.
        return by_device[device_id]

    mock_relay.fetch_bundle_handler.side_effect = lambda u: by_device[1]
    # Override the per-device fetch so each device returns its own bundle.

    # The contacts router uses fetch_bundles (multi-device); the
    # conversations router uses fetch_bundle(username, device_id=N) for
    # each peer device when establishing a session.
    # Patch the contacts-router relay_fetch_bundle as well — it's
    # imported there, but we don't actually use it because add_contact
    # only calls fetch_bundles. Sending then uses
    # `app.routers.conversations.relay_fetch_bundle`.
    response = client.post("/api/contacts", json={"username": username})
    assert response.status_code == 201, response.text
    return bundle_d1, bundle_d2, by_device


def test_add_contact_persists_one_row_per_device(client, mock_relay):
    _init(client)
    _add_two_device_contact(client, mock_relay)

    listed = client.get("/api/contacts").json()
    assert len(listed) == 1
    entry = listed[0]
    assert entry["username"] == "bob_t"
    assert entry["device_count"] == 2


def test_send_1to1_fans_out_to_every_peer_device(client, mock_relay, monkeypatch):
    """A single send must produce one outgoing envelope per peer device."""
    _init(client)
    _, _, by_device = _add_two_device_contact(client, mock_relay)

    # Make the per-device X3DH bundle fetch return the right device's bundle.
    def fake_fetch_bundle(
        username, device_id=relay_client.DEFAULT_DEVICE_ID
    ):
        mock_relay.fetch_bundle_calls.append(
            {"username": username, "device_id": device_id}
        )
        return by_device[device_id]

    monkeypatch.setattr(
        "app.routers.conversations.relay_fetch_bundle", fake_fetch_bundle
    )

    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "fan-out test"},
    )
    assert response.status_code == 201, response.text

    # One envelope per device.
    targets = sorted(
        (call["to_username"], call["to_device_id"])
        for call in mock_relay.post_message_calls
    )
    assert targets == [("bob_t", 1), ("bob_t", 2)]

    # Local history shows ONE entry — anchored on the primary device row.
    history = client.get("/api/conversations/bob_t/messages").json()
    assert len(history) == 1
    assert history[0]["body"] == "fan-out test"


def test_send_channel_fans_out_to_every_peer_device(
    client, mock_relay, monkeypatch
):
    """A channel send fans out SKDM + ciphertext to every peer device."""
    _init(client)
    _, _, by_device = _add_two_device_contact(client, mock_relay)

    def fake_fetch_bundle(
        username, device_id=relay_client.DEFAULT_DEVICE_ID
    ):
        mock_relay.fetch_bundle_calls.append(
            {"username": username, "device_id": device_id}
        )
        return by_device[device_id]

    monkeypatch.setattr(
        "app.routers.conversations.relay_fetch_bundle", fake_fetch_bundle
    )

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
        json={"body": "hola canal"},
    )
    assert response.status_code == 201, response.text
    summary = response.json()
    # The user-facing summary deduplicates by username — bob shows once.
    assert summary["delivered_to"] == ["bob_t"]
    assert summary["skdm_sent_to"] == ["bob_t"]

    # Two devices × (one SKDM + one ciphertext) = 4 envelopes.
    targets = sorted(
        (call["to_username"], call["to_device_id"])
        for call in mock_relay.post_message_calls
    )
    assert targets == [
        ("bob_t", 1),
        ("bob_t", 1),
        ("bob_t", 2),
        ("bob_t", 2),
    ]


def test_second_channel_send_does_not_repeat_skdm_to_known_devices(
    client, mock_relay, monkeypatch
):
    """The per-device distribution bookkeeping prevents duplicate SKDMs."""
    _init(client)
    _, _, by_device = _add_two_device_contact(client, mock_relay)

    def fake_fetch_bundle(
        username, device_id=relay_client.DEFAULT_DEVICE_ID
    ):
        return by_device[device_id]

    monkeypatch.setattr(
        "app.routers.conversations.relay_fetch_bundle", fake_fetch_bundle
    )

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

    client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "uno"},
    )
    first_count = len(mock_relay.post_message_calls)
    assert first_count == 4  # 2 SKDMs + 2 ciphertexts

    second = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "dos"},
    )
    assert second.status_code == 201
    summary = second.json()
    assert summary["skdm_sent_to"] == []
    # +2 envelopes (just the ciphertext for each device).
    assert len(mock_relay.post_message_calls) == first_count + 2


def test_remove_contact_drops_every_device_row(client, mock_relay):
    _init(client)
    _add_two_device_contact(client, mock_relay)
    assert client.get("/api/contacts").json()[0]["device_count"] == 2

    response = client.delete("/api/contacts/bob_t")
    assert response.status_code == 204
    assert client.get("/api/contacts").json() == []
