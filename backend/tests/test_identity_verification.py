"""Out-of-band identity verification (safety numbers).

Covers the new `/api/contacts/{u}/safety-number` and
`/api/contacts/{u}/verify` endpoints plus the staleness rule that
invalidates the verification when the peer's identity key changes.
"""

from __future__ import annotations

from app import relay_client
from app.crypto import (
    compute_safety_number,
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
)


def _init(client, username="alice_t", display_name="Alice T"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": display_name},
    )


def _add_bob(client, mock_relay, *, identity=None):
    bob = identity or generate_identity()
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
    return bob


# ── Safety number stability ────────────────────────────────────────────────


def test_safety_number_is_symmetric():
    """compute_safety_number is order-independent."""
    a = bytes(range(32))
    b = bytes(range(32, 64))
    sn_ab = compute_safety_number(a, b)
    sn_ba = compute_safety_number(b, a)
    assert sn_ab.hex == sn_ba.hex
    assert sn_ab.formatted == sn_ba.formatted


def test_safety_number_changes_with_input():
    """Distinct identity keys produce distinct fingerprints."""
    a = bytes(32)
    b = bytes([1] * 32)
    c = bytes([2] * 32)
    assert compute_safety_number(a, b).hex != compute_safety_number(a, c).hex


# ── Endpoint round-trip ────────────────────────────────────────────────────


def test_get_safety_number_returns_symmetric_hex(client, mock_relay):
    _init(client)
    bob = _add_bob(client, mock_relay)
    response = client.get("/api/contacts/bob_t/safety-number")
    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "bob_t"
    assert body["verified_at"] is None

    me_pub = bytes.fromhex(client.get("/api/identity/me").json()["identity_public_key"])
    expected = compute_safety_number(me_pub, bob.identity_public_key)
    assert body["hex"] == expected.hex
    assert body["formatted"] == expected.formatted


def test_get_safety_number_404_for_unknown_contact(client):
    _init(client)
    response = client.get("/api/contacts/ghost_t/safety-number")
    assert response.status_code == 404


def test_verify_with_correct_fingerprint_marks_contact(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sn = client.get("/api/contacts/bob_t/safety-number").json()
    response = client.post(
        "/api/contacts/bob_t/verify",
        json={"fingerprint_hex": sn["hex"]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "bob_t"
    assert body["verified_at"] is not None

    listed = client.get("/api/contacts").json()
    assert listed[0]["verified_at"] is not None


def test_verify_with_wrong_fingerprint_rejected(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    response = client.post(
        "/api/contacts/bob_t/verify",
        json={"fingerprint_hex": "0" * 64},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "fingerprint_mismatch"


def test_verify_request_validates_fingerprint_length(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    short = client.post(
        "/api/contacts/bob_t/verify",
        json={"fingerprint_hex": "abcd"},
    )
    assert short.status_code == 422


def test_unverify_clears_state(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sn = client.get("/api/contacts/bob_t/safety-number").json()
    client.post(
        "/api/contacts/bob_t/verify",
        json={"fingerprint_hex": sn["hex"]},
    )
    assert client.get("/api/contacts").json()[0]["verified_at"] is not None
    response = client.delete("/api/contacts/bob_t/verify")
    assert response.status_code == 204
    assert client.get("/api/contacts").json()[0]["verified_at"] is None


# ── Staleness on identity-key change ────────────────────────────────────────


def test_verification_goes_stale_when_peer_pubkey_changes(client, mock_relay):
    """If the stored fingerprint no longer matches, the contact reads as unverified."""
    _init(client)
    _add_bob(client, mock_relay)
    sn = client.get("/api/contacts/bob_t/safety-number").json()
    client.post(
        "/api/contacts/bob_t/verify",
        json={"fingerprint_hex": sn["hex"]},
    )
    assert client.get("/api/contacts").json()[0]["verified_at"] is not None

    # Simulate the peer rotating identity keys by updating the local
    # Contact row's `identity_public_key` directly.
    from app.database import engine
    from app.models import Contact
    from sqlmodel import Session, select

    with Session(engine) as s:
        bob_row = s.exec(select(Contact).where(Contact.username == "bob_t")).first()
        assert bob_row is not None
        bob_row.identity_public_key = bytes(32)
        s.add(bob_row)
        s.commit()

    listed = client.get("/api/contacts").json()
    assert listed[0]["verified_at"] is None  # stale → invalidated

    # The safety-number endpoint also reports verified_at=None now.
    response = client.get("/api/contacts/bob_t/safety-number").json()
    assert response["verified_at"] is None


def test_remove_contact_drops_its_verification(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    sn = client.get("/api/contacts/bob_t/safety-number").json()
    client.post(
        "/api/contacts/bob_t/verify",
        json={"fingerprint_hex": sn["hex"]},
    )
    assert client.delete("/api/contacts/bob_t").status_code == 204

    # Re-add bob from a fresh identity; the previous verification must
    # not auto-apply.
    _add_bob(client, mock_relay)
    listed = client.get("/api/contacts").json()
    assert listed[0]["verified_at"] is None
