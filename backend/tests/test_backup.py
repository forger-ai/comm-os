"""Local backup export/import — round-trip and conflict resolution.

The tests use a single TestClient install: export, wipe the DB, then
import. Wiping is a stand-in for "install on a fresh machine"; the
shared identity is recreated from the same recovery phrase before
import so the seed-encrypted container can be opened.
"""

from __future__ import annotations

from app import relay_client
from app.crypto import (
    decrypt_backup,
    encrypt_backup,
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
    seed_from_phrase,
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


# ── Crypto helpers ─────────────────────────────────────────────────────────


def test_encrypt_decrypt_round_trip():
    seed = bytes(range(32))
    blob = encrypt_backup(b"hello backup", seed)
    assert blob.startswith(b"COMMOSBK")
    assert blob[8] == 0x01
    assert decrypt_backup(blob, seed) == b"hello backup"


def test_decrypt_with_wrong_seed_raises_corrupt():
    from app.crypto import BackupCorrupt

    seed = bytes(range(32))
    blob = encrypt_backup(b"x", seed)
    bad_seed = bytes(reversed(seed))
    try:
        decrypt_backup(blob, bad_seed)
        assert False, "expected BackupCorrupt"
    except BackupCorrupt:
        pass


def test_decrypt_rejects_bad_magic():
    from app.crypto import BackupCorrupt

    try:
        decrypt_backup(b"NOTAMAGIC" + b"\x00" * 64, bytes(32))
        assert False, "expected BackupCorrupt"
    except BackupCorrupt:
        pass


# ── HTTP endpoints ─────────────────────────────────────────────────────────


def test_export_returns_encrypted_archive(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    client.post(
        "/api/conversations/bob_t/messages", json={"body": "hola backup"}
    )

    response = client.post("/api/backup/export")
    assert response.status_code == 200
    assert (
        response.headers["content-type"] == "application/octet-stream"
    )
    assert response.content.startswith(b"COMMOSBK")
    # Decrypt with the user's seed to verify it's a real zip.
    from app.database import engine
    from app.models import Identity
    from sqlmodel import Session, select

    with Session(engine) as s:
        identity = s.exec(select(Identity)).one()
        assert identity.seed is not None
        plain = decrypt_backup(response.content, identity.seed)
    assert plain[:2] == b"PK"  # zip magic


def test_export_409_when_identity_not_initialized(client):
    response = client.post("/api/backup/export")
    assert response.status_code == 409


def test_import_round_trip_recovers_messages_and_contacts(client, mock_relay):
    """Full export → wipe → re-init → import recovers history."""
    _init(client)
    phrase = client.get("/api/identity/recovery-phrase").json()["phrase"]
    _add_bob(client, mock_relay)
    client.post(
        "/api/conversations/bob_t/messages", json={"body": "antes del backup"}
    )
    backup_bytes = client.post("/api/backup/export").content

    # Wipe local state to simulate a fresh machine.
    from app.database import engine
    from app.database_ext import init_app_db
    from sqlmodel import SQLModel

    SQLModel.metadata.drop_all(engine)
    from sqlalchemy import text

    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS message_search"))
    init_app_db()

    # Restore the identity using the same phrase so the seed matches.
    restore = client.post(
        "/api/identity/restore",
        json={
            "username": "alice_t",
            "display_name": "Alice T",
            "recovery_phrase": phrase,
        },
    )
    assert restore.status_code == 201

    # Import the backup. multipart upload + recovery phrase form field.
    response = client.post(
        "/api/backup/import",
        files={
            "file": (
                "alice.commos-backup",
                backup_bytes,
                "application/octet-stream",
            )
        },
        data={"recovery_phrase": phrase},
    )
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["contacts_added"] == 1
    assert summary["messages_added"] == 1

    contacts = client.get("/api/contacts").json()
    assert any(c["username"] == "bob_t" for c in contacts)
    history = client.get("/api/conversations/bob_t/messages").json()
    assert [m["body"] for m in history] == ["antes del backup"]


def test_import_is_idempotent_on_repeat(client, mock_relay):
    _init(client)
    phrase = client.get("/api/identity/recovery-phrase").json()["phrase"]
    _add_bob(client, mock_relay)
    client.post(
        "/api/conversations/bob_t/messages", json={"body": "x"}
    )
    backup_bytes = client.post("/api/backup/export").content

    # Import twice on the same install — second import should be a no-op
    # because every row's stable handle already exists.
    first = client.post(
        "/api/backup/import",
        files={"file": ("b.commos-backup", backup_bytes, "application/octet-stream")},
        data={"recovery_phrase": phrase},
    )
    assert first.status_code == 200
    first_summary = first.json()
    # The export had alice's own identity/contact already present, so
    # the first import sees 0 contacts to add (alice doesn't export
    # herself as a contact). Messages also: the source message already
    # exists locally with the same client_id, so it's skipped.
    assert first_summary["messages_added"] == 0
    assert first_summary["contacts_added"] == 0

    second = client.post(
        "/api/backup/import",
        files={"file": ("b.commos-backup", backup_bytes, "application/octet-stream")},
        data={"recovery_phrase": phrase},
    )
    assert second.status_code == 200
    assert second.json() == first_summary


def test_import_with_wrong_phrase_returns_400(client, mock_relay):
    _init(client)
    _add_bob(client, mock_relay)
    backup_bytes = client.post("/api/backup/export").content
    # 24 valid BIP39 words that don't match alice's seed.
    bad_phrase = "abandon " * 23 + "art"
    response = client.post(
        "/api/backup/import",
        files={"file": ("b.commos-backup", backup_bytes, "application/octet-stream")},
        data={"recovery_phrase": bad_phrase},
    )
    assert response.status_code == 400
    assert "backup_invalid" in response.json()["detail"]


def test_import_with_garbage_payload_returns_400(client):
    _init(client)
    response = client.post(
        "/api/backup/import",
        files={"file": ("bad", b"NOT A BACKUP", "application/octet-stream")},
        data={"recovery_phrase": client.get("/api/identity/recovery-phrase").json()["phrase"]},
    )
    assert response.status_code == 400


def test_export_includes_reactions_and_verifications(client, mock_relay):
    """Export captures the small but important side data too."""
    import json
    import zipfile
    from io import BytesIO

    from app.crypto import decrypt_backup
    from app.database import engine
    from app.models import Identity
    from sqlmodel import Session, select

    _init(client)
    _add_bob(client, mock_relay)
    msg = client.post(
        "/api/conversations/bob_t/messages", json={"body": "react me"}
    ).json()
    client.post(
        f"/api/conversations/bob_t/messages/{msg['client_id']}/reactions",
        json={"emoji": "👍"},
    )
    # Verify bob too.
    sn = client.get("/api/contacts/bob_t/safety-number").json()
    client.post(
        "/api/contacts/bob_t/verify",
        json={"fingerprint_hex": sn["hex"]},
    )

    blob = client.post("/api/backup/export").content
    with Session(engine) as s:
        seed = s.exec(select(Identity)).one().seed
    archive = decrypt_backup(blob, seed)
    with zipfile.ZipFile(BytesIO(archive), "r") as zf:
        reactions = json.loads(zf.read("reactions.json"))
        verifs = json.loads(zf.read("verifications.json"))
    assert len(reactions) == 1
    assert reactions[0]["emoji"] == "👍"
    assert len(verifs) == 1
    assert verifs[0]["username"] == "bob_t"
