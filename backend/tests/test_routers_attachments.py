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
