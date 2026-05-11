"""History sync between own devices.

Source device builds the same encrypted backup the export endpoint
produces, uploads it to the relay's blob store, and sends a
`history_sync_offer` envelope to every other device of the local
user. The receiver fetches the blob, decrypts with the shared seed,
and merges into local history idempotently.

These tests cover three layers:

  - `POST /api/backup/sync-to-siblings`: the source-side endpoint
    uploads + offers correctly (or no-ops when there are no siblings).
  - Receive dispatcher (`_process_history_sync_offer`): downloads the
    blob, decrypts, applies, persists a dedup record.
  - Dedup: a repeated offer for the same `blob_id` is a no-op.
"""

from __future__ import annotations

import asyncio
import base64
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


def _init(client, username="alice_t"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": "Alice T"},
    )


def _add_bob(client, mock_relay):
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
    assert response.status_code == 201


# ── Sync source ────────────────────────────────────────────────────────────


def test_sync_to_siblings_with_no_siblings_uploads_but_notifies_zero(
    client, mock_relay
):
    _init(client)
    response = client.post("/api/backup/sync-to-siblings")
    assert response.status_code == 200
    body = response.json()
    assert body["siblings_notified"] == 0
    assert isinstance(body["blob_id"], str) and len(body["blob_id"]) > 0
    assert body["size"] > 0
    # Backup blob was uploaded to the relay's blob store.
    assert len(mock_relay.upload_blob_calls) == 1


def test_sync_to_siblings_offers_blob_to_every_sibling(client, mock_relay):
    """When alice has a sibling at device 2, the sync sends one
    `history_sync_offer` envelope to it."""
    _init(client)
    _add_bob(client, mock_relay)

    # Build a fake sibling bundle (alice@d2) so sibling discovery picks
    # it up. Same-seed devices share the signing key in production; for
    # the test we just need any bundle with `device_id != 1` under the
    # local user's username.
    sibling_identity = generate_identity()
    sib_spk = generate_signed_prekey(
        sibling_identity.signing_private_key, key_id=1
    )
    sib_opk = generate_one_time_prekeys(1)[0]
    sib_bundle = relay_client.FetchedBundle(
        username="alice_t",
        device_id=2,
        display_name="Alice T (laptop)",
        registration_id=sibling_identity.registration_id,
        identity_public_key=sibling_identity.identity_public_key,
        signing_public_key=sibling_identity.signing_public_key,
        signed_prekey=relay_client.FetchedSignedPreKey(
            key_id=sib_spk.key_id,
            public_key=sib_spk.public_key,
            signature=sib_spk.signature,
        ),
        one_time_prekey=relay_client.FetchedOneTimePreKey(
            key_id=sib_opk.key_id, public_key=sib_opk.public_key
        ),
    )

    def per_username(u):
        return [sib_bundle] if u == "alice_t" else []

    mock_relay.fetch_bundles_handler.side_effect = per_username
    mock_relay.fetch_bundle_handler.side_effect = lambda u: sib_bundle

    response = client.post("/api/backup/sync-to-siblings")
    assert response.status_code == 200
    body = response.json()
    assert body["siblings_notified"] == 1
    # One envelope: the history_sync_offer to alice@d2.
    targets = [
        (c["to_username"], c["to_device_id"])
        for c in mock_relay.post_message_calls
    ]
    assert ("alice_t", 2) in targets


def test_sync_409_without_identity(client):
    response = client.post("/api/backup/sync-to-siblings")
    assert response.status_code == 409


# ── Receive side ───────────────────────────────────────────────────────────


def test_history_sync_offer_pull_imports_payload(client, mock_relay):
    """The receive dispatcher fetches the blob and applies the archive.

    Plays the role of: alice@d2 receives a `history_sync_offer`
    envelope from alice@d1 referencing a blob already in the relay.
    We construct a real encrypted backup on the same install (so the
    seed matches) and serve it back as the `download_blob` response.
    """
    # 1. Build a backup containing one message so we can verify the
    #    import produced something.
    _init(client)
    _add_bob(client, mock_relay)
    client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "originalmente en device 1"},
    )

    # 2. Snapshot the encrypted backup bytes the sync would upload.
    sync = client.post("/api/backup/sync-to-siblings").json()
    blob_id = sync["blob_id"]
    encrypted = mock_relay.upload_blob_calls[-1]["payload"]

    # Configure the relay mock so `download_blob(blob_id)` returns
    # exactly those bytes.
    mock_relay.download_blob_handler.side_effect = (
        lambda bid, auth: encrypted if bid == blob_id else b""
    )

    # 3. Wipe everything EXCEPT identity + seed, so we can verify the
    #    history-sync receive path actually re-inserts the missing
    #    rows. Easiest: delete the message and the contact directly.
    from app.database import engine
    from app.models import (
        Contact,
        ContactVerification,
        HistorySyncImport,
        Message,
        Reaction,
        Session as SessionRow,
    )
    from sqlmodel import Session as DbSession
    from sqlmodel import select

    with DbSession(engine) as s:
        # Delete in FK-respecting order: messages and sessions both
        # reference Contact rows.
        for row in s.exec(select(Message)).all():
            s.delete(row)
        s.flush()
        for row in s.exec(select(SessionRow)).all():
            s.delete(row)
        s.flush()
        for row in s.exec(select(Contact)).all():
            s.delete(row)
        for row in s.exec(select(ContactVerification)).all():
            s.delete(row)
        for row in s.exec(select(Reaction)).all():
            s.delete(row)
        s.commit()

    assert client.get("/api/contacts").json() == []

    # 4. Inject a `history_sync_offer` 1:1 envelope sent by alice
    #    herself (sibling). Build it via the same X3DH initial path
    #    used elsewhere in the multi-device tests.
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
        "kind": "history_sync_offer",
        "blob_id": blob_id,
        "size": len(encrypted),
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
    # Sender claims to be alice@d2 (us, sibling).
    mock_relay.pull_handler.return_value = [
        relay_client.PendingRelayMessage(
            from_username="alice_t",
            from_device_id=2,
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    pull = client.post("/api/conversations/pull")
    assert pull.status_code == 200
    assert pull.json() == {"decrypted": 1, "skipped": 0, "reasons": []}

    # The receive path called download_blob(...) with the offered id.
    assert blob_id in mock_relay.download_blob_calls

    # The history was restored.
    contacts = client.get("/api/contacts").json()
    assert any(c["username"] == "bob_t" for c in contacts)
    history = client.get("/api/conversations/bob_t/messages").json()
    assert any(m["body"] == "originalmente en device 1" for m in history)

    # The dedup record exists.
    with DbSession(engine) as s:
        records = s.exec(select(HistorySyncImport)).all()
        assert len(records) == 1
        assert records[0].blob_id == blob_id


def test_history_sync_offer_from_non_sibling_rejected(client, mock_relay):
    """An offer from a peer (not one of our own devices) is dropped."""
    _init(client)
    _add_bob(client, mock_relay)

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
        "kind": "history_sync_offer",
        "blob_id": "deadbeef",
        "size": 1,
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
            from_username="stranger_t",
            from_device_id=1,
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    pull = client.post("/api/conversations/pull")
    summary = pull.json()
    assert summary["decrypted"] == 0
    assert summary["skipped"] == 1
    assert any("history_sync_from_non_self" in r for r in summary["reasons"])

    # The relay's download_blob was NEVER called: we rejected before
    # reaching out.
    assert mock_relay.download_blob_calls == []


def test_history_sync_offer_dedupe_on_repeat(client, mock_relay):
    """A second offer with the same blob_id is a no-op."""
    _init(client)

    # Pre-seed a HistorySyncImport for blob_id "X" so the dispatcher
    # short-circuits before downloading.
    from app.database import engine
    from app.models import HistorySyncImport
    from sqlmodel import Session

    with Session(engine) as s:
        s.add(
            HistorySyncImport(
                blob_id="X",
                source_username="alice_t",
                source_device_id=2,
            )
        )
        s.commit()

    # Build any sibling envelope referencing "X".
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

    async def _build():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=me_spk_pub,
            plaintext=json.dumps(
                {"kind": "history_sync_offer", "blob_id": "X", "size": 1}
            ).encode("utf-8"),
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

    pull = client.post("/api/conversations/pull")
    # Decrypted=1 (envelope was valid) but no download attempted.
    assert pull.json()["decrypted"] == 1
    assert mock_relay.download_blob_calls == []
