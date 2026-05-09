from __future__ import annotations

from app import relay_client
from app.crypto import (
    derive_identity_from_seed,
    seed_from_phrase,
)


def _init(client, username="alice_t", display_name="Alice T"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": display_name},
    )


def test_me_returns_initialized_false_before_init(client):
    response = client.get("/api/identity/me")
    assert response.status_code == 200
    assert response.json() == {
        "initialized": False,
        "username": None,
        "display_name": None,
        "device_id": None,
        "identity_public_key": None,
        "signing_public_key": None,
        "registration_id": None,
        "created_at": None,
    }


def test_init_creates_identity_with_keys(client):
    response = _init(client)
    assert response.status_code == 201
    body = response.json()
    assert body["initialized"] is True
    assert body["username"] == "alice_t"
    assert len(body["identity_public_key"]) == 64  # 32 bytes hex
    assert len(body["signing_public_key"]) == 64

    me = client.get("/api/identity/me").json()
    assert me["identity_public_key"] == body["identity_public_key"]


def test_init_rejects_duplicate(client):
    assert _init(client).status_code == 201
    second = _init(client, username="another_t", display_name="X")
    assert second.status_code == 409
    assert second.json()["detail"] == "identity_already_initialized"


def test_init_rejects_invalid_username(client):
    response = client.post(
        "/api/identity/init",
        json={"username": "BadUsername", "display_name": "X"},
    )
    assert response.status_code == 422
    assert "string_pattern_mismatch" in response.text


def test_bundle_404_before_init(client):
    response = client.get("/api/identity/bundle")
    assert response.status_code == 404


def test_bundle_returns_signed_prekey_and_100_opks(client):
    _init(client)
    response = client.get("/api/identity/bundle")
    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "alice_t"
    assert body["signed_prekey"]["key_id"] == 1
    assert len(body["signed_prekey"]["public_key"]) == 64
    assert len(body["signed_prekey"]["signature"]) == 128
    assert len(body["one_time_prekeys"]) == 100
    assert body["one_time_prekeys"][0]["key_id"] == 1
    assert body["one_time_prekeys"][-1]["key_id"] == 100


def test_bundle_defaults_to_device_id_one(client):
    """A freshly-initialized identity declares `device_id=1` so legacy
    relays without multi-device support keep working."""
    _init(client)
    body = client.get("/api/identity/bundle").json()
    assert body["device_id"] == 1


def test_publish_sends_device_id_to_relay(client, mock_relay):
    """The publish payload reaching the relay carries `device_id=1`."""
    _init(client)
    response = client.post("/api/identity/publish")
    assert response.status_code == 200
    assert mock_relay.publish_calls, "expected publish_bundle to be called"
    last = mock_relay.publish_calls[-1]
    assert last["payload"]["device_id"] == 1
    assert last["auth"].device_id == 1


def test_recovery_phrase_round_trips_to_same_keys(client):
    _init(client)
    me = client.get("/api/identity/me").json()
    phrase_resp = client.get("/api/identity/recovery-phrase")
    assert phrase_resp.status_code == 200
    phrase = phrase_resp.json()["phrase"]
    assert len(phrase.split()) == 24

    seed = seed_from_phrase(phrase)
    derived = derive_identity_from_seed(seed)
    assert derived.identity_public_key.hex() == me["identity_public_key"]
    assert derived.signing_public_key.hex() == me["signing_public_key"]


def test_recovery_phrase_404_when_not_initialized(client):
    assert client.get("/api/identity/recovery-phrase").status_code == 404


def test_restore_yields_same_keys_on_fresh_db(client):
    _init(client, username="alice_t")
    pre_keys = client.get("/api/identity/me").json()
    phrase = client.get("/api/identity/recovery-phrase").json()["phrase"]

    # Wipe DB by re-running fixture-style: drop and recreate
    from app.database import engine
    from app.database_ext import init_app_db
    from sqlmodel import SQLModel

    SQLModel.metadata.drop_all(engine)
    init_app_db()

    assert client.get("/api/identity/me").json()["initialized"] is False

    restore = client.post(
        "/api/identity/restore",
        json={
            "username": "alice_t",
            "display_name": "Alice T",
            "recovery_phrase": phrase,
        },
    )
    assert restore.status_code == 201
    body = restore.json()
    assert body["identity_public_key"] == pre_keys["identity_public_key"]
    assert body["signing_public_key"] == pre_keys["signing_public_key"]
    assert body["registration_id"] == pre_keys["registration_id"]


def test_restore_rejects_bad_phrase(client):
    response = client.post(
        "/api/identity/restore",
        json={
            "username": "alice_t",
            "display_name": "Alice T",
            "recovery_phrase": "abandon abandon abandon",
        },
    )
    assert response.status_code == 422
    assert "invalid_recovery_phrase" in response.json()["detail"]


def test_restore_rejects_when_already_initialized(client):
    _init(client)
    phrase = client.get("/api/identity/recovery-phrase").json()["phrase"]
    response = client.post(
        "/api/identity/restore",
        json={
            "username": "alice_t",
            "display_name": "X",
            "recovery_phrase": phrase,
        },
    )
    assert response.status_code == 409


def test_publish_signs_and_calls_relay(client, mock_relay):
    _init(client)
    response = client.post("/api/identity/publish")
    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "alice_t"
    assert body["one_time_prekey_count"] == 100

    assert len(mock_relay.publish_calls) == 1
    call = mock_relay.publish_calls[0]
    assert call["auth"].username == "alice_t"
    assert call["payload"]["username"] == "alice_t"
    assert len(call["payload"]["one_time_prekeys"]) == 100


def test_publish_404_when_no_identity(client, mock_relay):
    response = client.post("/api/identity/publish")
    assert response.status_code == 404


def test_publish_relay_unauthorized_maps_to_502(client, mock_relay):
    _init(client)
    mock_relay.publish_handler.side_effect = relay_client.RelayUnauthorized("nope")
    response = client.post("/api/identity/publish")
    assert response.status_code == 502


def test_publish_relay_unavailable_maps_to_503(client, mock_relay):
    _init(client)
    mock_relay.publish_handler.side_effect = relay_client.RelayUnavailable("dns")
    response = client.post("/api/identity/publish")
    assert response.status_code == 503


def test_refill_skips_above_threshold(client, mock_relay):
    _init(client)
    mock_relay.fetch_stats_handler.return_value = relay_client.BundleStats(
        remaining_one_time_prekeys=80, pending_messages=0
    )
    response = client.post("/api/identity/refill-prekeys", json={})
    assert response.status_code == 200
    body = response.json()
    assert body["generated"] == 0
    assert body["skipped_reason"] == "above_threshold"
    assert body["remote_remaining_before"] == 80
    assert mock_relay.publish_calls == []


def test_refill_generates_when_below_threshold(client, mock_relay):
    _init(client)
    mock_relay.fetch_stats_handler.return_value = relay_client.BundleStats(
        remaining_one_time_prekeys=5, pending_messages=0
    )
    response = client.post(
        "/api/identity/refill-prekeys", json={"threshold": 20, "target": 100}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["generated"] == 95  # 100 - 5
    assert body["skipped_reason"] is None
    assert body["local_unconsumed_after"] == 195  # 100 initial + 95 new
    assert len(mock_relay.publish_calls) == 1


def test_refill_returns_not_published_when_relay_404(client, mock_relay):
    _init(client)
    mock_relay.fetch_stats_handler.side_effect = relay_client.RelayBundleNotFound(
        "alice_t"
    )
    response = client.post("/api/identity/refill-prekeys", json={})
    assert response.status_code == 200
    assert response.json()["skipped_reason"] == "not_published_yet"
    assert mock_relay.publish_calls == []


def test_refill_rejects_threshold_above_target(client):
    response = client.post(
        "/api/identity/refill-prekeys",
        json={"threshold": 200, "target": 100},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "threshold_above_target"
