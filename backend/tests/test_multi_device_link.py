"""Multi-device linking + self-fan-out (Fase C).

These tests cover:
- `POST /api/identity/link` — registering a second device of the same
  user from the recovery phrase.
- Send-side self-fan-out: a 1:1 user_message also reaches the user's
  other devices via a `self_sync_message` envelope kind.
- Receive-side: a self_sync envelope from a sibling device is persisted
  as outgoing local history.
"""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime, timezone

from app import relay_client
from app.crypto import (
    derive_active,
    derive_identity_from_seed,
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
    seed_from_phrase,
    start_active,
)


def _init(client, username="alice_t", display_name="Alice T"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": display_name},
    )


def _build_bundle_for(
    username: str,
    *,
    device_id: int,
    identity=None,
):
    if identity is None:
        identity = generate_identity()
    spk = generate_signed_prekey(identity.signing_private_key, key_id=1)
    opk = generate_one_time_prekeys(1)[0]
    return identity, relay_client.FetchedBundle(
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


# ── /api/identity/link ──────────────────────────────────────────────────────


def test_link_creates_identity_with_chosen_device_id(client, mock_relay):
    """A second-device install picks `device_id=2` and reuses the seed."""
    # 1. Get the recovery phrase from a primary install.
    _init(client)
    phrase = client.get("/api/identity/recovery-phrase").json()["phrase"]
    me = client.get("/api/identity/me").json()

    # 2. Wipe the install and pretend we are a fresh second machine.
    from app.database import engine
    from app.database_ext import init_app_db
    from sqlmodel import SQLModel

    SQLModel.metadata.drop_all(engine)
    init_app_db()

    # 3. Link as device 2.
    response = client.post(
        "/api/identity/link",
        json={
            "username": "alice_t",
            "display_name": "Alice T (laptop)",
            "recovery_phrase": phrase,
            "device_id": 2,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    # Long-term keys are derived from the seed — same as device 1.
    assert body["identity_public_key"] == me["identity_public_key"]
    assert body["signing_public_key"] == me["signing_public_key"]

    # 4. The local Identity row carries device_id=2.
    from app.models import Identity
    from sqlmodel import Session

    with Session(engine) as s:
        ident = s.exec(__import__("sqlmodel").select(Identity)).first()
        assert ident is not None
        assert ident.device_id == 2

    # 5. Bundle response declares device_id=2 for relay registration.
    bundle = client.get("/api/identity/bundle").json()
    assert bundle["device_id"] == 2


def test_link_rejects_device_id_one(client):
    """`/link` is for siblings only (>=2); device_id=1 is the primary path."""
    response = client.post(
        "/api/identity/link",
        json={
            "username": "alice_t",
            "display_name": "Alice T",
            "recovery_phrase": "x" * 24,
            "device_id": 1,
        },
    )
    assert response.status_code == 422


def test_link_rejects_when_local_identity_already_exists(client):
    _init(client)
    phrase = client.get("/api/identity/recovery-phrase").json()["phrase"]
    response = client.post(
        "/api/identity/link",
        json={
            "username": "alice_t",
            "display_name": "Alice T",
            "recovery_phrase": phrase,
            "device_id": 2,
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "identity_already_initialized"


# ── Self-fan-out on send ────────────────────────────────────────────────────


def _add_bob_contact(client, mock_relay):
    bob_identity, bundle = _build_bundle_for("bob_t", device_id=1)

    def per_username(u):
        if u == "bob_t":
            return [bundle]
        return []

    mock_relay.fetch_bundles_handler.side_effect = per_username
    mock_relay.fetch_bundle_handler.side_effect = lambda u: bundle
    response = client.post("/api/contacts", json={"username": "bob_t"})
    assert response.status_code == 201
    return bob_identity, bundle


def test_send_to_peer_also_fans_out_to_own_other_devices(client, mock_relay):
    """A 1:1 send produces one envelope per peer device + one per sibling."""
    _init(client)
    bob_identity, bob_bundle = _add_bob_contact(client, mock_relay)

    # Pretend the user has a sibling laptop at device_id=2.
    sibling_identity, sibling_bundle = _build_bundle_for("alice_t", device_id=2)

    def per_username(u):
        if u == "bob_t":
            return [bob_bundle]
        if u == "alice_t":
            return [sibling_bundle]
        return []

    by_device = {("bob_t", 1): bob_bundle, ("alice_t", 2): sibling_bundle}

    def fetch_bundle_for(u, device_id=relay_client.DEFAULT_DEVICE_ID):
        return by_device[(u, device_id)]

    mock_relay.fetch_bundles_handler.side_effect = per_username
    mock_relay.fetch_bundle_handler.side_effect = lambda u: by_device[(u, 1)]
    # The X3DH start uses fetch_bundle(username, device_id=N); patch it
    # to honor the device_id argument so each device gets its own bundle.
    import app.routers.conversations as _conv

    def fake_fetch_bundle(u, device_id=relay_client.DEFAULT_DEVICE_ID):
        mock_relay.fetch_bundle_calls.append(
            {"username": u, "device_id": device_id}
        )
        return fetch_bundle_for(u, device_id)

    _conv.relay_fetch_bundle = fake_fetch_bundle

    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "hola"},
    )
    assert response.status_code == 201, response.text

    # One envelope to bob, one self-sync to my sibling.
    targets = sorted(
        (call["to_username"], call["to_device_id"])
        for call in mock_relay.post_message_calls
    )
    assert targets == [("alice_t", 2), ("bob_t", 1)]


def test_send_without_siblings_does_not_change_history(client, mock_relay):
    """When no own siblings exist, send_message stays a single peer fan-out."""
    _init(client)
    _add_bob_contact(client, mock_relay)

    # The default fetch_bundles for "alice_t" returns []; nothing to fan
    # out to. Behavior should match Fase B exactly.
    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "hola"},
    )
    assert response.status_code == 201
    targets = [
        (c["to_username"], c["to_device_id"])
        for c in mock_relay.post_message_calls
    ]
    assert targets == [("bob_t", 1)]
    assert len(client.get("/api/conversations/bob_t/messages").json()) == 1


# ── Receive-side: self_sync envelope creates outgoing history ──────────────


def test_self_sync_envelope_creates_outgoing_message(client, mock_relay):
    """An envelope kind=self_sync_message lands as `direction=outgoing`.

    Plays the role of "device 2 of alice receives a self-sync from device
    1 saying 'I sent X to bob.'" The receiving device must show that
    message as outgoing in its bob conversation.
    """
    # Bob is a contact on device 2 (we picked device 2 here for variety,
    # but the receive-side logic doesn't care about our own device_id).
    _init(client)
    _add_bob_contact(client, mock_relay)

    # Build an X3DH initial envelope from a "sibling" of the local
    # identity (device 1) addressed to us. Same signing+identity keys
    # because siblings share the seed.
    me_bundle = client.get("/api/identity/bundle").json()
    me_id_pub = bytes.fromhex(me_bundle["identity_public_key"])
    me_spk_pub = bytes.fromhex(me_bundle["signed_prekey"]["public_key"])
    me_opk = me_bundle["one_time_prekeys"][0]
    me_opk_pub = bytes.fromhex(me_opk["public_key"])
    me_opk_id = me_opk["key_id"]

    # The "sibling" uses the SAME long-term identity (same seed). The
    # receive side trusts the per-session ratchet — the sibling could
    # in fact use any identity_public_key from a verified-by-relay
    # registration; we build a fresh one here for test simplicity.
    sibling = generate_identity()
    active = derive_active(
        own_identity_private=sibling.identity_private_key,
        own_identity_public=sibling.identity_public_key,
        contact_identity_public=me_id_pub,
        contact_signed_prekey_public=me_spk_pub,
        contact_one_time_prekey_public=me_opk_pub,
        contact_one_time_prekey_id=me_opk_id,
    )

    payload = {
        "kind": "self_sync_message",
        "to_username": "bob_t",
        "body": "lo mandé desde el desktop",
        "attachments": [],
    }

    async def _build():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=me_spk_pub,
            plaintext=json.dumps(payload).encode("utf-8"),
            associated_data=sibling.identity_public_key + me_id_pub,
        )

    started = asyncio.run(_build())
    wire = started.initial_message
    envelope = {
        "version": 1,
        "x3dh": {
            "identity_public_key": sibling.identity_public_key.hex(),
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
    # Sender claims to be "alice_t" device 2 (us, sibling).
    mock_relay.pull_handler.return_value = [
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            from_device_id=2,
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    response = client.post("/api/conversations/pull")
    assert response.status_code == 200
    assert response.json() == {"decrypted": 1, "skipped": 0, "reasons": []}

    history = client.get("/api/conversations/bob_t/messages").json()
    assert len(history) == 1
    assert history[0]["direction"] == "outgoing"
    assert history[0]["body"] == "lo mandé desde el desktop"


def test_self_sync_envelope_from_unknown_peer_is_dropped(client, mock_relay):
    """If the local DB doesn't have the to_username yet, drop with a reason."""
    _init(client)

    me_bundle = client.get("/api/identity/bundle").json()
    me_id_pub = bytes.fromhex(me_bundle["identity_public_key"])
    me_spk_pub = bytes.fromhex(me_bundle["signed_prekey"]["public_key"])
    me_opk = me_bundle["one_time_prekeys"][0]
    me_opk_pub = bytes.fromhex(me_opk["public_key"])
    me_opk_id = me_opk["key_id"]
    sibling = generate_identity()
    active = derive_active(
        own_identity_private=sibling.identity_private_key,
        own_identity_public=sibling.identity_public_key,
        contact_identity_public=me_id_pub,
        contact_signed_prekey_public=me_spk_pub,
        contact_one_time_prekey_public=me_opk_pub,
        contact_one_time_prekey_id=me_opk_id,
    )
    payload = {
        "kind": "self_sync_message",
        "to_username": "stranger_t",
        "body": "no debería persistir",
        "attachments": [],
    }

    async def _build():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=me_spk_pub,
            plaintext=json.dumps(payload).encode("utf-8"),
            associated_data=sibling.identity_public_key + me_id_pub,
        )

    started = asyncio.run(_build())
    wire = started.initial_message
    envelope = {
        "version": 1,
        "x3dh": {
            "identity_public_key": sibling.identity_public_key.hex(),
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
            from_device_id=2,
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    response = client.post("/api/conversations/pull")
    summary = response.json()
    assert summary["decrypted"] == 0
    assert summary["skipped"] == 1
    assert any("self_sync_unknown_peer" in r for r in summary["reasons"])
