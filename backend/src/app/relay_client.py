"""HTTP client for the comm-os-relay server.

Wraps the relay's REST surface in typed Python calls. Every request that
mutates relay state or reads private data (`/register`, `/messages`,
`/messages/pending/{username}`) is signed with the local identity's
Ed25519 signing key.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import httpx
from nacl.signing import SigningKey

DEFAULT_RELAY_URL = "http://127.0.0.1:8766"


def _relay_base_url() -> str:
    raw = os.getenv("RELAY_URL", "").strip()
    return (raw or DEFAULT_RELAY_URL).rstrip("/")


DEFAULT_DEVICE_ID = 1


@dataclass(frozen=True)
class RelayCredentials:
    """Material needed to sign authenticated requests to the relay.

    Multi-device clients pass `device_id` so the relay can resolve the
    matching per-device signing key. Default is 1 — the legacy
    single-device assumption.
    """

    username: str
    signing_private_key: bytes
    device_id: int = DEFAULT_DEVICE_ID


@dataclass(frozen=True)
class FetchedSignedPreKey:
    key_id: int
    public_key: bytes
    signature: bytes


@dataclass(frozen=True)
class FetchedOneTimePreKey:
    key_id: int
    public_key: bytes


@dataclass(frozen=True)
class FetchedBundle:
    username: str
    display_name: str
    registration_id: int
    identity_public_key: bytes
    signing_public_key: bytes
    signed_prekey: FetchedSignedPreKey
    one_time_prekey: Optional[FetchedOneTimePreKey]
    device_id: int = DEFAULT_DEVICE_ID


@dataclass(frozen=True)
class PendingRelayMessage:
    from_username: str
    received_at: datetime
    envelope: dict[str, Any]
    from_device_id: int = DEFAULT_DEVICE_ID


class RelayUnavailable(Exception):
    """The relay could not be reached at all."""


class RelayBundleNotFound(Exception):
    """The relay does not know this username."""


class RelayRecipientUnknown(Exception):
    """The relay does not know the message recipient."""


class RelayUnauthorized(Exception):
    """The relay rejected the request as unauthenticated or forged."""


class RelayError(Exception):
    """The relay returned an unexpected error."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"relay_error:{status_code}:{detail}")
        self.status_code = status_code
        self.detail = detail


def _sign_headers(
    *,
    method: str,
    path: str,
    body: bytes,
    auth: RelayCredentials,
) -> dict[str, str]:
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(16)
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = (
        f"{method}\n{path}\n{timestamp}\n{nonce}\n{body_hash}".encode("ascii")
    )
    signature = SigningKey(auth.signing_private_key).sign(canonical).signature
    return {
        "X-CommOs-Username": auth.username,
        "X-CommOs-Device-Id": str(auth.device_id),
        "X-CommOs-Signature": signature.hex(),
        "X-CommOs-Timestamp": timestamp,
        "X-CommOs-Nonce": nonce,
    }


def _path_from_url(url: str) -> str:
    return httpx.URL(url).path


def _raise_for_status(
    response: httpx.Response,
    *,
    expected_status: int,
    not_found_exception: Optional[type[Exception]] = None,
    not_found_arg: Optional[str] = None,
) -> None:
    if response.status_code == expected_status:
        return
    if response.status_code == 401:
        raise RelayUnauthorized(response.text)
    if response.status_code == 403:
        raise RelayUnauthorized(response.text)
    if response.status_code == 404 and not_found_exception is not None:
        if not_found_arg is not None:
            raise not_found_exception(not_found_arg)
        raise not_found_exception()
    raise RelayError(response.status_code, response.text)


def publish_bundle(payload: dict[str, Any], auth: RelayCredentials) -> None:
    """Publish a bundle to the relay.

    The request is signed with the same key that is being registered as
    the bundle's `signing_public_key`. The relay verifies the signature
    against the embedded key on first registration and against the
    stored key on later refreshes.
    """
    url = f"{_relay_base_url()}/register"
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        method="POST",
        path=_path_from_url(url),
        body=body,
        auth=auth,
    )
    headers["Content-Type"] = "application/json"
    try:
        response = httpx.post(url, content=body, headers=headers, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    _raise_for_status(response, expected_status=204)


@dataclass(frozen=True)
class BundleStats:
    remaining_one_time_prekeys: int
    pending_messages: int


def fetch_bundle_stats(
    username: str, device_id: int = DEFAULT_DEVICE_ID
) -> BundleStats:
    """Read the relay's count of remaining OPKs and pending messages.

    Public read; the relay rate-limits this per IP. Multi-device callers
    pass `device_id` to scope the counts to a specific device.
    """
    url = f"{_relay_base_url()}/bundle/{username}/stats"
    params = {"device_id": device_id} if device_id != DEFAULT_DEVICE_ID else None
    try:
        response = httpx.get(url, params=params, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayBundleNotFound(username)
    if response.status_code != 200:
        raise RelayError(response.status_code, response.text)

    body = response.json()
    return BundleStats(
        remaining_one_time_prekeys=body.get("remaining_one_time_prekeys", 0),
        pending_messages=body.get("pending_messages", 0),
    )


def _hydrate_bundle(body: dict[str, Any]) -> FetchedBundle:
    spk = body["signed_prekey"]
    opk = body.get("one_time_prekey")
    return FetchedBundle(
        username=body["username"],
        device_id=body.get("device_id", DEFAULT_DEVICE_ID),
        display_name=body["display_name"],
        registration_id=body["registration_id"],
        identity_public_key=bytes.fromhex(body["identity_public_key"]),
        signing_public_key=bytes.fromhex(body["signing_public_key"]),
        signed_prekey=FetchedSignedPreKey(
            key_id=spk["key_id"],
            public_key=bytes.fromhex(spk["public_key"]),
            signature=bytes.fromhex(spk["signature"]),
        ),
        one_time_prekey=(
            FetchedOneTimePreKey(
                key_id=opk["key_id"],
                public_key=bytes.fromhex(opk["public_key"]),
            )
            if opk
            else None
        ),
    )


def fetch_bundle(
    username: str, device_id: int = DEFAULT_DEVICE_ID
) -> FetchedBundle:
    """Fetch a single device's bundle from the relay.

    Public read; no signature required. Defaults to `device_id=1` to
    match legacy single-device clients.
    """
    url = f"{_relay_base_url()}/bundle/{username}"
    params = {"device_id": device_id} if device_id != DEFAULT_DEVICE_ID else None
    try:
        response = httpx.get(url, params=params, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayBundleNotFound(username)
    if response.status_code != 200:
        raise RelayError(response.status_code, response.text)

    return _hydrate_bundle(response.json())


def fetch_bundles(username: str) -> list[FetchedBundle]:
    """Enumerate every registered device's bundle for a username.

    Multi-device fan-out callers use this to encrypt to every peer
    device. Each call consumes one one-time pre-key per device.
    """
    url = f"{_relay_base_url()}/bundles/{username}"
    try:
        response = httpx.get(url, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayBundleNotFound(username)
    if response.status_code != 200:
        raise RelayError(response.status_code, response.text)

    body = response.json()
    return [_hydrate_bundle(b) for b in body.get("bundles", [])]


def post_message(
    *,
    to_username: str,
    envelope: dict[str, Any],
    auth: RelayCredentials,
    to_device_id: int = DEFAULT_DEVICE_ID,
) -> None:
    """Hand an opaque envelope to the relay for delivery.

    The signed sender (`auth.username`, `auth.device_id`) is the
    from-side on the wire; `to_device_id` selects which of the
    recipient's devices receives this envelope.
    """
    url = f"{_relay_base_url()}/messages"
    payload = {
        "from_username": auth.username,
        "from_device_id": auth.device_id,
        "to_username": to_username,
        "to_device_id": to_device_id,
        "envelope": envelope,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        method="POST",
        path=_path_from_url(url),
        body=body,
        auth=auth,
    )
    headers["Content-Type"] = "application/json"
    try:
        response = httpx.post(url, content=body, headers=headers, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayRecipientUnknown(to_username)
    _raise_for_status(response, expected_status=204)


def pull_pending(auth: RelayCredentials) -> list[PendingRelayMessage]:
    """Drain pending messages addressed to the authenticated device."""
    url = f"{_relay_base_url()}/messages/pending/{auth.username}"
    headers = _sign_headers(
        method="GET",
        path=_path_from_url(url),
        body=b"",
        auth=auth,
    )
    try:
        response = httpx.get(url, headers=headers, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayBundleNotFound(auth.username)
    _raise_for_status(response, expected_status=200)

    body = response.json()
    return [
        PendingRelayMessage(
            from_username=item["from_username"],
            from_device_id=item.get("from_device_id", DEFAULT_DEVICE_ID),
            received_at=datetime.fromisoformat(item["received_at"]),
            envelope=item["envelope"],
        )
        for item in body.get("messages", [])
    ]


# ── Blob storage ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class BlobUploadResult:
    blob_id: str
    size: int


def upload_blob(payload: bytes, auth: RelayCredentials) -> BlobUploadResult:
    """Upload a ciphertext blob to the relay. Returns the relay-assigned id."""
    url = f"{_relay_base_url()}/blob"
    headers = _sign_headers(
        method="POST",
        path=_path_from_url(url),
        body=payload,
        auth=auth,
    )
    headers["Content-Type"] = "application/octet-stream"
    try:
        response = httpx.post(
            url, content=payload, headers=headers, timeout=60.0
        )
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    _raise_for_status(response, expected_status=201)
    body = response.json()
    return BlobUploadResult(blob_id=body["blob_id"], size=body["size"])


def download_blob(blob_id: str, auth: RelayCredentials) -> bytes:
    """Download a ciphertext blob from the relay by its id."""
    url = f"{_relay_base_url()}/blob/{blob_id}"
    headers = _sign_headers(
        method="GET",
        path=_path_from_url(url),
        body=b"",
        auth=auth,
    )
    try:
        response = httpx.get(url, headers=headers, timeout=60.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayBundleNotFound(blob_id)
    _raise_for_status(response, expected_status=200)
    return response.content
