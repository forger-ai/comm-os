"""Edit / delete / reaction across 1:1 and channel scopes.

These tests focus on the local round-trip via the new HTTP endpoints
(`PATCH /api/conversations/...`, `DELETE`, `POST .../reactions`) plus
their channel counterparts. The receive side of the wire format is
exercised indirectly: the same handlers fire when the local user is
the sender (we update our own row directly) and when an envelope
arrives from a peer (the dispatcher routes by kind). Full
peer-receive simulation lives in the multi-device tests.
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
    assert response.status_code == 201, response.text


# ── 1:1 ─────────────────────────────────────────────────────────────────────


def test_send_message_persists_client_id(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    response = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "hola"},
    )
    assert response.status_code == 201
    body = response.json()
    assert isinstance(body["client_id"], str) and len(body["client_id"]) == 32


def test_edit_message_updates_body_and_marks_edited(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sent = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "primera"},
    ).json()
    client_id = sent["client_id"]

    edit = client.patch(
        f"/api/conversations/bob_t/messages/{client_id}",
        json={"body": "primera (corregida)"},
    )
    assert edit.status_code == 200
    body = edit.json()
    assert body["body"] == "primera (corregida)"
    assert body["edited_at"] is not None

    history = client.get("/api/conversations/bob_t/messages").json()
    assert history[-1]["body"] == "primera (corregida)"
    assert history[-1]["edited_at"] is not None


def test_edit_unknown_message_returns_404(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    response = client.patch(
        "/api/conversations/bob_t/messages/ghost-id",
        json={"body": "x"},
    )
    assert response.status_code == 404


def test_delete_message_marks_deleted_and_clears_body(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sent = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "borrame"},
    ).json()
    client_id = sent["client_id"]

    response = client.delete(
        f"/api/conversations/bob_t/messages/{client_id}",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["deleted_at"] is not None
    assert body["body"] == ""


def test_delete_already_deleted_returns_409(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sent = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "una vez"},
    ).json()
    client_id = sent["client_id"]
    assert client.delete(
        f"/api/conversations/bob_t/messages/{client_id}",
    ).status_code == 200
    second = client.delete(
        f"/api/conversations/bob_t/messages/{client_id}",
    )
    assert second.status_code == 409


def test_add_reaction_appears_in_message_response(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sent = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "react me"},
    ).json()
    client_id = sent["client_id"]

    response = client.post(
        f"/api/conversations/bob_t/messages/{client_id}/reactions",
        json={"emoji": "👍"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["reactions"] == [
        {"emoji": "👍", "reactor_username": "alice_t"}
    ]


def test_add_same_reaction_twice_is_idempotent(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sent = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "x"},
    ).json()
    cid = sent["client_id"]
    first = client.post(
        f"/api/conversations/bob_t/messages/{cid}/reactions",
        json={"emoji": "🙂"},
    )
    second = client.post(
        f"/api/conversations/bob_t/messages/{cid}/reactions",
        json={"emoji": "🙂"},
    )
    assert first.status_code == 200
    assert second.status_code == 200
    assert len(second.json()["reactions"]) == 1


def test_remove_reaction_drops_it(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sent = client.post(
        "/api/conversations/bob_t/messages",
        json={"body": "x"},
    ).json()
    cid = sent["client_id"]
    client.post(
        f"/api/conversations/bob_t/messages/{cid}/reactions",
        json={"emoji": "❤️"},
    )
    response = client.delete(
        f"/api/conversations/bob_t/messages/{cid}/reactions/❤️",
    )
    assert response.status_code == 200
    assert response.json()["reactions"] == []


# ── Channel ─────────────────────────────────────────────────────────────────


def test_channel_send_persists_client_id(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()
    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "hola canal"},
    )
    assert response.status_code == 201
    msg = response.json()["message"]
    assert isinstance(msg["client_id"], str) and len(msg["client_id"]) == 32


def test_channel_edit_and_delete(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()
    sent = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "primera"},
    ).json()["message"]
    cid = sent["client_id"]

    edit = client.patch(
        f"/api/channels/{channel['id']}/messages/{cid}",
        json={"body": "primera (corregida)"},
    )
    assert edit.status_code == 200
    assert edit.json()["body"] == "primera (corregida)"
    assert edit.json()["edited_at"] is not None

    deleted = client.delete(
        f"/api/channels/{channel['id']}/messages/{cid}",
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted_at"] is not None
    assert deleted.json()["body"] == ""


def test_channel_reactions_round_trip(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()
    sent = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"body": "x"},
    ).json()["message"]
    cid = sent["client_id"]

    added = client.post(
        f"/api/channels/{channel['id']}/messages/{cid}/reactions",
        json={"emoji": "🚀"},
    )
    assert added.status_code == 200
    assert added.json()["reactions"] == [
        {"emoji": "🚀", "reactor_username": "alice_t"}
    ]

    removed = client.delete(
        f"/api/channels/{channel['id']}/messages/{cid}/reactions/🚀",
    )
    assert removed.status_code == 200
    assert removed.json()["reactions"] == []
