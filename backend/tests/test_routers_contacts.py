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


def _build_fetched_bundle(username="bob_t"):
    """Generate a fresh, valid signed bundle for `username` as the relay would return it."""
    bob = generate_identity()
    spk = generate_signed_prekey(bob.signing_private_key, key_id=1)
    opk = generate_one_time_prekeys(1)[0]
    return relay_client.FetchedBundle(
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


def test_list_contacts_empty(client):
    response = client.get("/api/contacts")
    assert response.status_code == 200
    assert response.json() == []


def test_add_contact_requires_identity(client, mock_relay):
    response = client.post("/api/contacts", json={"username": "bob_t"})
    assert response.status_code == 409
    assert response.json()["detail"] == "identity_not_initialized"


def test_add_contact_rejects_self(client, mock_relay):
    _init(client, username="alice_t")
    response = client.post("/api/contacts", json={"username": "alice_t"})
    assert response.status_code == 422
    assert response.json()["detail"] == "cannot_add_self"


def test_add_contact_rejects_invalid_username(client, mock_relay):
    _init(client)
    response = client.post("/api/contacts", json={"username": "Bad-Name"})
    assert response.status_code == 422


def test_add_contact_fetches_and_persists(client, mock_relay):
    _init(client)
    bundle = _build_fetched_bundle("bob_t")
    mock_relay.fetch_bundle_handler.return_value = bundle

    response = client.post("/api/contacts", json={"username": "bob_t"})
    assert response.status_code == 201
    body = response.json()
    assert body["username"] == "bob_t"
    assert body["identity_public_key"] == bundle.identity_public_key.hex()

    # add_contact uses fetch_bundles (multi-device aware); the
    # default mock wraps the single fetch_bundle_handler return into a
    # one-device list so the call still goes through fetch_bundle_handler.
    assert mock_relay.fetch_bundles_calls == ["bob_t"]

    listed = client.get("/api/contacts").json()
    assert len(listed) == 1
    assert listed[0]["username"] == "bob_t"


def test_add_contact_rejects_duplicate(client, mock_relay):
    _init(client)
    mock_relay.fetch_bundle_handler.return_value = _build_fetched_bundle("bob_t")
    assert client.post("/api/contacts", json={"username": "bob_t"}).status_code == 201
    second = client.post("/api/contacts", json={"username": "bob_t"})
    assert second.status_code == 409
    assert second.json()["detail"] == "contact_already_exists"


def test_add_contact_returns_404_when_relay_404(client, mock_relay):
    _init(client)
    mock_relay.fetch_bundle_handler.side_effect = relay_client.RelayBundleNotFound(
        "ghost_t"
    )
    response = client.post("/api/contacts", json={"username": "ghost_t"})
    assert response.status_code == 404
    assert response.json()["detail"] == "bundle_not_found_at_relay"


def test_add_contact_503_on_relay_unavailable(client, mock_relay):
    _init(client)
    mock_relay.fetch_bundle_handler.side_effect = relay_client.RelayUnavailable("dns")
    response = client.post("/api/contacts", json={"username": "bob_t"})
    assert response.status_code == 503


def test_add_contact_400_on_bad_signature(client, mock_relay):
    _init(client)
    bad_bundle = _build_fetched_bundle("bob_t")
    # Tamper with the signature to a valid-length but wrong value.
    tampered = relay_client.FetchedBundle(
        username=bad_bundle.username,
        display_name=bad_bundle.display_name,
        registration_id=bad_bundle.registration_id,
        identity_public_key=bad_bundle.identity_public_key,
        signing_public_key=bad_bundle.signing_public_key,
        signed_prekey=relay_client.FetchedSignedPreKey(
            key_id=bad_bundle.signed_prekey.key_id,
            public_key=bad_bundle.signed_prekey.public_key,
            signature=b"\x00" * 64,
        ),
        one_time_prekey=bad_bundle.one_time_prekey,
    )
    mock_relay.fetch_bundle_handler.return_value = tampered
    response = client.post("/api/contacts", json={"username": "bob_t"})
    assert response.status_code == 400
    assert response.json()["detail"] == "signed_prekey_signature_invalid"


def test_remove_contact_returns_204(client, mock_relay):
    _init(client)
    mock_relay.fetch_bundle_handler.return_value = _build_fetched_bundle("bob_t")
    client.post("/api/contacts", json={"username": "bob_t"})
    response = client.delete("/api/contacts/bob_t")
    assert response.status_code == 204
    assert client.get("/api/contacts").json() == []


def test_remove_contact_404_when_unknown(client):
    _init(client)
    response = client.delete("/api/contacts/unknown_t")
    assert response.status_code == 404
