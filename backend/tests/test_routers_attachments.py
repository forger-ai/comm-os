from __future__ import annotations

from io import BytesIO
from pathlib import Path

from app import relay_client


def _init(client):
    return client.post(
        "/api/identity/init",
        json={"username": "alice_t", "display_name": "Alice T"},
    )


def _upload(client, mock_relay, *, body=b"contenido del archivo", filename="report.txt", mime="text/plain"):
    """Helper that uploads a file via the multipart endpoint."""
    captured: dict[str, bytes] = {}

    def capture(payload, auth):
        captured["payload"] = payload
        return relay_client.BlobUploadResult(
            blob_id=f"blob-{filename}", size=len(payload)
        )

    mock_relay.upload_blob_handler.side_effect = capture
    response = client.post(
        "/api/attachments",
        files={"file": (filename, BytesIO(body), mime)},
    )
    return response, captured.get("payload")


def test_upload_attachment_returns_metadata(client, mock_relay):
    _init(client)
    response, ciphertext = _upload(client, mock_relay)
    assert response.status_code == 201
    body = response.json()
    assert body["filename"] == "report.txt"
    assert body["mime"] == "text/plain"
    assert body["size"] == len(b"contenido del archivo")
    assert body["direction"] == "outgoing"
    assert body["relay_blob_id"].startswith("blob-")
    assert body["has_local"] is True
    # The ciphertext sent to the relay must NOT match the plaintext.
    assert ciphertext is not None
    assert b"contenido del archivo" not in ciphertext
    assert len(ciphertext) >= 12  # at least the AES-GCM nonce


def test_upload_persists_local_cache(client, mock_relay):
    _init(client)
    response, _ = _upload(client, mock_relay, body=b"hello local cache")
    attachment_id = response.json()["id"]

    # Local file exists at the documented path; we don't assert the
    # exact directory layout to keep the test resilient.
    metadata = client.get(f"/api/attachments/{attachment_id}").json()
    assert metadata["has_local"] is True


def test_get_attachment_metadata_404(client):
    _init(client)
    response = client.get("/api/attachments/nonexistent")
    assert response.status_code == 404


def test_get_content_serves_local_cache_without_relay(client, mock_relay):
    _init(client)
    response, _ = _upload(client, mock_relay, body=b"local-only payload")
    attachment_id = response.json()["id"]
    mock_relay.download_blob_calls.clear()

    download = client.get(f"/api/attachments/{attachment_id}/content")
    assert download.status_code == 200
    assert download.content == b"local-only payload"
    assert (
        download.headers["content-disposition"]
        == 'attachment; filename="report.txt"'
    )
    # No relay round-trip when the local cache is present.
    assert mock_relay.download_blob_calls == []


def test_get_content_falls_back_to_relay(client, mock_relay):
    _init(client)
    response, ciphertext = _upload(client, mock_relay, body=b"recover from relay")
    attachment_id = response.json()["id"]

    # Simulate a stale local cache by clearing the local_path manually.
    from app.database import engine
    from app.models import Attachment
    from sqlmodel import Session as DbSession

    with DbSession(engine) as s:
        att = s.get(Attachment, attachment_id)
        assert att is not None
        if att.local_path:
            try:
                Path(att.local_path).unlink()
            except FileNotFoundError:
                pass
        att.local_path = None
        s.add(att)
        s.commit()

    mock_relay.download_blob_handler.return_value = ciphertext

    download = client.get(f"/api/attachments/{attachment_id}/content")
    assert download.status_code == 200
    assert download.content == b"recover from relay"
    assert mock_relay.download_blob_calls == [response.json()["relay_blob_id"]]


def test_upload_empty_file_rejected(client, mock_relay):
    _init(client)
    response = client.post(
        "/api/attachments",
        files={"file": ("empty.bin", BytesIO(b""), "application/octet-stream")},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "empty_file"


def test_upload_too_large_rejected(client, mock_relay):
    _init(client)
    huge = b"\x00" * (50 * 1024 * 1024 + 1)
    response = client.post(
        "/api/attachments",
        files={"file": ("big.bin", BytesIO(huge), "application/octet-stream")},
    )
    assert response.status_code == 413


def test_relay_unavailable_on_upload_maps_to_503(client, mock_relay):
    _init(client)
    mock_relay.upload_blob_handler.side_effect = relay_client.RelayUnavailable("dns")
    response = client.post(
        "/api/attachments",
        files={"file": ("x.txt", BytesIO(b"hi"), "text/plain")},
    )
    assert response.status_code == 503


def test_relay_404_on_download_maps_to_404(client, mock_relay):
    _init(client)
    response, _ = _upload(client, mock_relay, body=b"data")
    attachment_id = response.json()["id"]

    from app.database import engine
    from app.models import Attachment
    from sqlmodel import Session as DbSession

    with DbSession(engine) as s:
        att = s.get(Attachment, attachment_id)
        assert att is not None
        if att.local_path:
            try:
                Path(att.local_path).unlink()
            except FileNotFoundError:
                pass
        att.local_path = None
        s.add(att)
        s.commit()

    mock_relay.download_blob_handler.side_effect = relay_client.RelayBundleNotFound(
        "blob"
    )
    download = client.get(f"/api/attachments/{attachment_id}/content")
    assert download.status_code == 404
    assert download.json()["detail"] == "blob_not_found_at_relay"


def test_decrypt_failure_when_ciphertext_tampered(client, mock_relay):
    """A tampered ciphertext is rejected by AEAD and surfaced as 400."""
    _init(client)
    response, _ = _upload(client, mock_relay, body=b"contenido")
    attachment_id = response.json()["id"]

    from app.database import engine
    from app.models import Attachment
    from sqlmodel import Session as DbSession

    with DbSession(engine) as s:
        att = s.get(Attachment, attachment_id)
        assert att is not None
        if att.local_path:
            try:
                Path(att.local_path).unlink()
            except FileNotFoundError:
                pass
        att.local_path = None
        s.add(att)
        s.commit()

    # Return random bytes that won't pass AEAD authentication.
    mock_relay.download_blob_handler.return_value = b"\x00" * 64
    download = client.get(f"/api/attachments/{attachment_id}/content")
    assert download.status_code == 400
    assert "attachment_decrypt_failed" in download.json()["detail"]


# ── Wire-up with messages ────────────────────────────────────────────────────


def _add_bob_contact(client, mock_relay):
    from app.crypto import (
        generate_identity,
        generate_one_time_prekeys,
        generate_signed_prekey,
    )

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


def test_send_1to1_with_attachment_links_row_and_envelope(client, mock_relay):
    _init(client)
    upload_response, _ = _upload(client, mock_relay, body=b"adjunto-data")
    attachment_id = upload_response.json()["id"]

    _add_bob_contact(client, mock_relay)

    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "mira esto", "attachment_ids": [attachment_id]},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["body"] == "mira esto"
    assert len(body["attachments"]) == 1
    assert body["attachments"][0]["id"] == attachment_id
    assert body["attachments"][0]["filename"] == "report.txt"

    # The relay envelope (encrypted) is captured. The wrapper passed to
    # send_one_to_one_payload becomes the ratchet plaintext, so we cannot
    # introspect it from the relay-facing envelope. Sanity-check that
    # the outgoing post_message_calls happened — exactly one for the
    # initial X3DH message.
    assert len(mock_relay.post_message_calls) == 1


def test_send_1to1_rejects_unknown_attachment(client, mock_relay):
    _init(client)
    _add_bob_contact(client, mock_relay)
    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "hola", "attachment_ids": ["nope"]},
    )
    assert response.status_code == 404
    assert "attachment_not_found" in response.json()["detail"]


def test_send_1to1_rejects_already_linked_attachment(client, mock_relay):
    _init(client)
    upload_response, _ = _upload(client, mock_relay)
    attachment_id = upload_response.json()["id"]
    _add_bob_contact(client, mock_relay)
    client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "uno", "attachment_ids": [attachment_id]},
    )
    second = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "dos", "attachment_ids": [attachment_id]},
    )
    assert second.status_code == 409
    assert "attachment_already_linked" in second.json()["detail"]


def test_send_1to1_rejects_empty_body_and_no_attachments(client, mock_relay):
    _init(client)
    _add_bob_contact(client, mock_relay)
    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "   "},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "body_or_attachments_required"


def test_pull_1to1_with_attachments_creates_incoming_rows(client, mock_relay):
    """The local user pulls an envelope that includes an attachment payload."""
    import asyncio
    import base64
    import json
    from datetime import datetime, timezone

    from app.crypto import (
        derive_active,
        generate_identity,
        start_active,
    )

    _init(client)
    me_bundle = client.get("/api/identity/bundle").json()

    sender = generate_identity()
    me_id_pub = bytes.fromhex(me_bundle["identity_public_key"])
    me_spk_pub = bytes.fromhex(me_bundle["signed_prekey"]["public_key"])
    me_opk = me_bundle["one_time_prekeys"][0]
    me_opk_pub = bytes.fromhex(me_opk["public_key"])
    me_opk_id = me_opk["key_id"]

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
        "body": "te mando el reporte",
        "attachments": [
            {
                "blob_id": "blob-from-sender",
                "aead_key_hex": ("aa" * 32),
                "filename": "report.pdf",
                "mime": "application/pdf",
                "size": 123,
            }
        ],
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
            received_at=datetime.now(timezone.utc),
            envelope=envelope,
        )
    ]

    response = client.post("/api/conversations/pull")
    assert response.status_code == 200
    assert response.json() == {"decrypted": 1, "skipped": 0, "reasons": []}

    history = client.get("/api/conversations/sender_t/messages").json()
    assert len(history) == 1
    incoming = history[0]
    assert incoming["body"] == "te mando el reporte"
    assert len(incoming["attachments"]) == 1
    att = incoming["attachments"][0]
    assert att["filename"] == "report.pdf"
    assert att["mime"] == "application/pdf"
    assert att["size"] == 123


# ── Channel attachment wire-up ───────────────────────────────────────────────


def _make_channel_with_bob(client, mock_relay):
    """Create a workspace + channel where alice (local) and bob are members."""
    _add_bob_contact(client, mock_relay)
    workspace = client.post("/api/workspaces", json={"name": "Pyme SA"}).json()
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
    return workspace["id"], channel["id"]


def test_send_channel_message_with_attachment_links_row(client, mock_relay):
    _init(client)
    upload_response, _ = _upload(client, mock_relay, body=b"adjunto-canal")
    attachment_id = upload_response.json()["id"]

    _, channel_id = _make_channel_with_bob(client, mock_relay)

    response = client.post(
        f"/api/channels/{channel_id}/messages",
        json={"body": "miren esto", "attachment_ids": [attachment_id]},
    )
    assert response.status_code == 201
    summary = response.json()
    assert summary["message"]["body"] == "miren esto"
    assert len(summary["message"]["attachments"]) == 1
    assert summary["message"]["attachments"][0]["id"] == attachment_id
    assert summary["delivered_to"] == ["bob_t"]


def test_send_channel_message_rejects_empty_body_no_attachments(client, mock_relay):
    _init(client)
    _, channel_id = _make_channel_with_bob(client, mock_relay)
    response = client.post(
        f"/api/channels/{channel_id}/messages",
        json={"body": "   "},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "body_or_attachments_required"


def test_pull_channel_message_with_attachments_creates_incoming_rows(
    client, mock_relay
):
    """An incoming channel ciphertext carrying attachment metadata persists rows."""
    import asyncio
    import base64
    import json as _json
    from datetime import datetime, timezone

    from app.crypto import (
        derive_active,
        distribution_from_state,
        encrypt_group,
        generate_identity,
        generate_sender_key,
        start_active,
    )

    # Use bob as the local identity so the sender (alice) is a peer.
    client.post(
        "/api/identity/init",
        json={"username": "bob_t", "display_name": "Bob T"},
    )
    bob_bundle = client.get("/api/identity/bundle").json()

    alice = generate_identity()
    sender_state = generate_sender_key()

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

    # 1) SKDM bootstrap envelope (initial X3DH 1:1).
    skdm_payload = {
        "kind": "skdm",
        "workspace_id": "ws-att-1",
        "workspace_name": "Pyme",
        "workspace_owner_username": "alice_t",
        "channel_id": "ch-att-1",
        "channel_name": "general",
        "distribution": distribution_from_state(sender_state).to_dict(),
    }

    associated_data_1to1 = alice.identity_public_key + bob_id_pub

    async def _build_initial():
        return await start_active(
            shared_secret=active.shared_secret,
            recipient_ratchet_pub=bob_spk_pub,
            plaintext=_json.dumps(skdm_payload).encode("utf-8"),
            associated_data=associated_data_1to1,
        )

    started = asyncio.run(_build_initial())
    initial_wire = started.initial_message
    alice_ratchet = started.ratchet

    skdm_envelope = {
        "version": 1,
        "x3dh": {
            "identity_public_key": alice.identity_public_key.hex(),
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

    # 2) The channel ciphertext now wraps {body, attachments} as JSON inside
    #    encrypt_group, matching what the sender router does.
    inner = _json.dumps(
        {
            "body": "te paso el archivo",
            "attachments": [
                {
                    "blob_id": "blob-channel-1",
                    "aead_key_hex": ("bb" * 32),
                    "filename": "agenda.pdf",
                    "mime": "application/pdf",
                    "size": 456,
                }
            ],
        }
    ).encode("utf-8")

    channel_associated_data = b"channel:ch-att-1:alice_t"
    ciphertext = encrypt_group(sender_state, inner, channel_associated_data)
    channel_payload = {
        "kind": "channel_message",
        "channel_id": "ch-att-1",
        "ciphertext": ciphertext.to_dict(),
    }

    async def _build_subsequent():
        return await alice_ratchet.encrypt(
            _json.dumps(channel_payload).encode("utf-8"),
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

    history = client.get("/api/channels/ch-att-1/messages").json()
    assert len(history) == 1
    incoming = history[0]
    assert incoming["direction"] == "incoming"
    assert incoming["body"] == "te paso el archivo"
    assert len(incoming["attachments"]) == 1
    att = incoming["attachments"][0]
    assert att["filename"] == "agenda.pdf"
    assert att["mime"] == "application/pdf"
    assert att["size"] == 456
