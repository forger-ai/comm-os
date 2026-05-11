"""Reply / quote across 1:1 and channel scopes.

The send-side endpoints accept a `reply_to_client_id` that must
reference a non-deleted local message; the backend snapshots that
message's truncated body + sender username and includes them in the
encrypted envelope. The receive dispatcher persists those fields onto
the new row so the bubble can render the quote even on devices that
don't have the original.
"""

from __future__ import annotations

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


# ── 1:1 ────────────────────────────────────────────────────────────────────


def test_send_reply_persists_reply_to_on_new_message(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    original = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "original"},
    ).json()
    cid = original["client_id"]

    reply = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "respondiendo", "reply_to_client_id": cid},
    )
    assert reply.status_code == 201
    body = reply.json()
    assert body["body"] == "respondiendo"
    assert body["reply_to"] == {
        "client_id": cid,
        "preview_body": "original",
        "sender_username": "alice_t",
    }


def test_reply_to_unknown_message_404(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "x", "reply_to_client_id": "ghost-uuid"},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "reply_target_not_found"


def test_reply_to_deleted_message_404(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    original = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "borrame"},
    ).json()
    cid = original["client_id"]
    client.delete(f"/api/conversations/bob_t/messages/{cid}")
    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "tarde", "reply_to_client_id": cid},
    )
    assert response.status_code == 404


def test_reply_preview_is_truncated_to_max(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    big_body = "x" * 1000
    original = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": big_body},
    ).json()
    cid = original["client_id"]

    reply = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "r", "reply_to_client_id": cid},
    ).json()
    # Default REPLY_PREVIEW_MAX = 200
    assert reply["reply_to"]["preview_body"] == "x" * 200


def test_edit_original_does_not_rewrite_existing_reply_preview(
    client, mock_relay
):
    """The reply quote is a snapshot at send time; editing the original
    later doesn't rewrite history."""
    _init(client)
    _add_bob(client, mock_relay)
    original = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "primera"},
    ).json()
    cid = original["client_id"]
    reply = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "una respuesta", "reply_to_client_id": cid},
    ).json()
    assert reply["reply_to"]["preview_body"] == "primera"

    client.patch(
        f"/api/conversations/bob_t/messages/{cid}",
        json={"body": "primera (corregida)"},
    )
    history = client.get("/api/conversations/bob_t/messages").json()
    reply_row = next(m for m in history if m["id"] == reply["id"])
    assert reply_row["reply_to"]["preview_body"] == "primera"


# ── Channel ────────────────────────────────────────────────────────────────


def test_channel_reply_persists_reply_to(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()
    original = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "primer hilo"},
    ).json()["message"]
    cid = original["client_id"]

    reply = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "respondo al hilo", "reply_to_client_id": cid},
    )
    assert reply.status_code == 201
    msg = reply.json()["message"]
    assert msg["body"] == "respondo al hilo"
    assert msg["reply_to"] == {
        "client_id": cid,
        "preview_body": "primer hilo",
        "sender_username": "alice_t",
    }


def test_channel_reply_to_unknown_message_404(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()
    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "x", "reply_to_client_id": "ghost"},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "reply_target_not_found"


def test_channel_reply_to_deleted_message_404(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()
    original = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "borrame"},
    ).json()["message"]
    cid = original["client_id"]
    client.delete(f"/api/channels/{channel['id']}/messages/{cid}")
    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "tarde", "reply_to_client_id": cid},
    )
    assert response.status_code == 404


def test_existing_messages_default_reply_to_null(client, mock_relay):
    """A message sent without `reply_to_client_id` reports `reply_to: null`."""
    _init(client)
    _add_bob(client, mock_relay)
    sent = client.post(
        "/api/conversations/bob_t/messages", json={"body": "hola"}
    ).json()
    assert sent["reply_to"] is None
