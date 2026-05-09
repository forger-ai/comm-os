"""Tests for the WebSocket push consumer that drives push-based delivery.

The consumer task itself is a long-lived loop with reconnect logic;
testing it end-to-end against a real relay is out of scope for unit
tests. Instead we verify the small surfaces that matter:

  - the `_sign_handshake` function produces well-formed `X-CommOs-*`
    headers covering `GET /ws` with an empty body;
  - `drain_pending_envelopes` (the shared helper extracted from the
    `POST /pull` endpoint) actually drains and persists locally with
    the same semantics as the HTTP path.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from datetime import datetime, timezone

from app import relay_client
from app.crypto import (
    derive_active,
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
    start_active,
)
from app.relay_ws_client import _sign_handshake


def _init(client, username="alice_t", display_name="Alice T"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": display_name},
    )


def test_sign_handshake_emits_required_headers(client):
    """The signed handshake covers GET /ws with empty body."""
    from app.database import engine
    from app.models import Identity
    from sqlmodel import Session, select

    _init(client)
    with Session(engine) as s:
        identity = s.exec(select(Identity)).one()

    headers = _sign_handshake(identity)
    assert headers["X-CommOs-Username"] == "alice_t"
    assert headers["X-CommOs-Device-Id"] == "1"
    assert len(headers["X-CommOs-Signature"]) == 128
    assert int(headers["X-CommOs-Timestamp"]) > 0
    assert len(headers["X-CommOs-Nonce"]) == 32

    # Independently verify the canonical signing input shape.
    from nacl.signing import VerifyKey

    body_hash = hashlib.sha256(b"").hexdigest()
    canonical = (
        f"GET\n/ws\n"
        f"{headers['X-CommOs-Timestamp']}\n"
        f"{headers['X-CommOs-Nonce']}\n"
        f"{body_hash}"
    ).encode("ascii")
    VerifyKey(identity.signing_public_key).verify(
        canonical, bytes.fromhex(headers["X-CommOs-Signature"])
    )


def test_drain_helper_consumes_pending_and_writes_history(client, mock_relay):
    """The shared drain helper produces the same effect as `POST /pull`."""
    _init(client)

    # Build a single incoming envelope identical to the
    # `test_pull_skdm_then_channel_message_decrypts` shape; we just
    # need ANY decrypt-able envelope to verify the helper writes
    # plaintext into local history.
    me_bundle = client.get("/api/identity/bundle").json()
    me_id_pub = bytes.fromhex(me_bundle["identity_public_key"])
    me_spk_pub = bytes.fromhex(me_bundle["signed_prekey"]["public_key"])
    me_opk = me_bundle["one_time_prekeys"][0]
    me_opk_pub = bytes.fromhex(me_opk["public_key"])
    me_opk_id = me_opk["key_id"]

    sender = generate_identity()
    active = derive_active(
        own_identity_private=sender.identity_private_key,
        own_identity_public=sender.identity_public_key,
        contact_identity_public=me_id_pub,
        contact_signed_prekey_public=me_spk_pub,
        contact_one_time_prekey_public=me_opk_pub,
        contact_one_time_prekey_id=me_opk_id,
    )
    payload = {
        "kind": "user_message",
        "body": "hola via push",
        "attachments": [],
    }

    async def _build():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=me_spk_pub,
            plaintext=json.dumps(payload).encode("utf-8"),
            associated_data=sender.identity_public_key + me_id_pub,
        )

    started = asyncio.run(_build())
    wire = started.initial_message
    envelope = {
        "version": 1,
        "x3dh": {
            "identity_public_key": sender.identity_public_key.hex(),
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
            from_username="sender_t",
            from_device_id=1,
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    # Call the helper directly with a fresh DB session, exactly as the
    # WS consumer would.
    from app.database import engine
    from app.models import Identity
    from app.routers.conversations import drain_pending_envelopes
    from sqlmodel import Session, select

    async def _run():
        with Session(engine) as session:
            identity = session.exec(select(Identity)).one()
            return await drain_pending_envelopes(session, identity)

    summary = asyncio.run(_run())
    assert summary.decrypted == 1
    assert summary.skipped == 0

    history = client.get("/api/conversations/sender_t/messages").json()
    assert len(history) == 1
    assert history[0]["body"] == "hola via push"
    assert history[0]["direction"] == "incoming"
