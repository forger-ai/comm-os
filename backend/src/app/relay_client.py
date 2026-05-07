"""HTTP client for the comm-os-relay server.

Wraps the relay's REST surface in typed Python calls. The relay never sees
private key material; this module only forwards what the local backend
already considers publishable.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import httpx

DEFAULT_RELAY_URL = "http://127.0.0.1:8766"


def _relay_base_url() -> str:
    raw = os.getenv("RELAY_URL", "").strip()
    return (raw or DEFAULT_RELAY_URL).rstrip("/")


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


@dataclass(frozen=True)
class PendingRelayMessage:
    from_username: str
    received_at: datetime
    envelope: dict[str, Any]


class RelayUnavailable(Exception):
    """The relay could not be reached at all."""


class RelayBundleNotFound(Exception):
    """The relay does not know this username."""


class RelayRecipientUnknown(Exception):
    """The relay does not know the message recipient."""


class RelayError(Exception):
    """The relay returned an unexpected error."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"relay_error:{status_code}:{detail}")
        self.status_code = status_code
        self.detail = detail


def publish_bundle(payload: dict) -> None:
    """Publish a bundle to the relay.

    Caller passes the JSON-serializable dict already in the relay's wire
    format (matching `GET /api/identity/bundle`).
    """
    url = f"{_relay_base_url()}/register"
    try:
        response = httpx.post(url, json=payload, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code != 204:
        raise RelayError(response.status_code, response.text)


def fetch_bundle(username: str) -> FetchedBundle:
    """Fetch a bundle from the relay. Consumes one one-time pre-key."""
    url = f"{_relay_base_url()}/bundle/{username}"
    try:
        response = httpx.get(url, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayBundleNotFound(username)
    if response.status_code != 200:
        raise RelayError(response.status_code, response.text)

    body = response.json()
    spk = body["signed_prekey"]
    opk = body.get("one_time_prekey")
    return FetchedBundle(
        username=body["username"],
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


def post_message(
    *,
    from_username: str,
    to_username: str,
    envelope: dict[str, Any],
) -> None:
    """Hand an opaque envelope to the relay for delivery."""
    url = f"{_relay_base_url()}/messages"
    payload = {
        "from_username": from_username,
        "to_username": to_username,
        "envelope": envelope,
    }
    try:
        response = httpx.post(url, json=payload, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayRecipientUnknown(to_username)
    if response.status_code != 204:
        raise RelayError(response.status_code, response.text)


def pull_pending(username: str) -> list[PendingRelayMessage]:
    """Drain pending messages addressed to this username."""
    url = f"{_relay_base_url()}/messages/pending/{username}"
    try:
        response = httpx.get(url, timeout=10.0)
    except httpx.HTTPError as error:
        raise RelayUnavailable(str(error)) from error

    if response.status_code == 404:
        raise RelayBundleNotFound(username)
    if response.status_code != 200:
        raise RelayError(response.status_code, response.text)

    body = response.json()
    return [
        PendingRelayMessage(
            from_username=item["from_username"],
            received_at=datetime.fromisoformat(item["received_at"]),
            envelope=item["envelope"],
        )
        for item in body.get("messages", [])
    ]
