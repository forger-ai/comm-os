"""Long-lived WebSocket consumer that drives push-based delivery.

A FastAPI lifespan task opens a WebSocket against the relay's `/ws`
endpoint, signed with the local identity's Ed25519 key. Whenever the
relay pushes `{"type": "new_pending"}` the consumer kicks a fresh
drain through `drain_pending_envelopes`, so newly-queued envelopes
become local plaintext history within tens of milliseconds rather than
waiting for the next 4-second frontend poll tick.

The polling path on the frontend continues to work as a fallback, so
the app stays usable when the relay is down or the WS handshake is
rejected.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import time
from typing import Optional

from sqlmodel import Session, select
from websockets import client as websockets_client
from websockets.exceptions import (
    ConnectionClosed,
    InvalidStatus,
    WebSocketException,
)

from app.database import engine
from app.models import Identity
from app.relay_client import _relay_base_url
from nacl.signing import SigningKey

log = logging.getLogger(__name__)


_INITIAL_BACKOFF_SECONDS = 1.0
_MAX_BACKOFF_SECONDS = 60.0
_NO_IDENTITY_BACKOFF_SECONDS = 5.0


def _ws_url() -> str:
    """Translate the relay base URL into its `/ws` WebSocket counterpart."""
    base = _relay_base_url()
    if base.startswith("https://"):
        return "wss://" + base[len("https://") :] + "/ws"
    if base.startswith("http://"):
        return "ws://" + base[len("http://") :] + "/ws"
    # Already a ws/wss URL (e.g. from RELAY_URL set to wss://).
    return base.rstrip("/") + "/ws"


def _ws_path() -> str:
    """Path used for canonical-signing input; must match the server's view."""
    from urllib.parse import urlparse

    parsed = urlparse(_ws_url())
    return parsed.path or "/ws"


def _sign_handshake(identity: Identity) -> dict[str, str]:
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(16)
    body_hash = hashlib.sha256(b"").hexdigest()
    canonical = (
        f"GET\n{_ws_path()}\n{timestamp}\n{nonce}\n{body_hash}".encode("ascii")
    )
    signature = SigningKey(identity.signing_private_key).sign(canonical).signature
    return {
        "X-CommOs-Username": identity.username,
        "X-CommOs-Device-Id": str(identity.device_id),
        "X-CommOs-Signature": signature.hex(),
        "X-CommOs-Timestamp": timestamp,
        "X-CommOs-Nonce": nonce,
    }


def _read_local_identity() -> Optional[Identity]:
    """Snapshot the local Identity row for handshake material."""
    with Session(engine) as session:
        return session.exec(select(Identity).limit(1)).first()


async def _trigger_drain() -> None:
    """Run a single drain pass against the relay, swallowing common errors.

    Imported lazily to avoid a circular import — `app.routers.conversations`
    imports nothing from this module, but importing it at module load
    time would force the router to be configured during this module's
    own import in tests that monkeypatch the router after the fact.
    """
    from app.routers.conversations import drain_pending_envelopes
    from app.relay_client import (
        RelayBundleNotFound,
        RelayError,
        RelayUnauthorized,
        RelayUnavailable,
    )

    identity = _read_local_identity()
    if identity is None:
        return
    with Session(engine) as session:
        try:
            await drain_pending_envelopes(session, identity)
        except (
            RelayBundleNotFound,
            RelayUnauthorized,
            RelayUnavailable,
            RelayError,
        ) as error:
            log.info("ws-driven drain skipped: %s", error)


async def _consume_one_session(stop_event: asyncio.Event) -> None:
    """Open a single WS session and forward push frames until it closes."""
    identity = _read_local_identity()
    if identity is None:
        await asyncio.wait_for(
            stop_event.wait(), timeout=_NO_IDENTITY_BACKOFF_SECONDS
        )
        return

    headers = _sign_handshake(identity)
    url = _ws_url()
    log.info("connecting push socket to %s as %s:%s",
             url, identity.username, identity.device_id)

    async with websockets_client.connect(
        url,
        additional_headers=list(headers.items()),
        max_size=64 * 1024,
        ping_interval=30,
        ping_timeout=30,
        close_timeout=5,
    ) as ws:
        # Drain once on connect to catch anything queued while we were
        # offline. The relay only pushes for envelopes enqueued AFTER
        # the WS is registered; we still need to flush stragglers.
        await _trigger_drain()

        recv_task = asyncio.create_task(ws.recv())
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            while True:
                done, _pending = await asyncio.wait(
                    {recv_task, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if stop_task in done:
                    return
                # recv_task completed
                try:
                    raw = recv_task.result()
                except ConnectionClosed:
                    return
                # On any push frame we just refresh — the relay's
                # current protocol is one-shot {"type":"new_pending"},
                # so no need to parse beyond logging.
                log.debug("push frame received: %r", raw)
                await _trigger_drain()
                recv_task = asyncio.create_task(ws.recv())
        finally:
            for task in (recv_task, stop_task):
                if not task.done():
                    task.cancel()


async def run_push_consumer(stop_event: asyncio.Event) -> None:
    """Maintain the WS connection forever, with exponential reconnect.

    Cancelling this coroutine (e.g. via FastAPI lifespan shutdown) sets
    the inner stop event and breaks the inner waits cleanly.
    """
    backoff = _INITIAL_BACKOFF_SECONDS
    while not stop_event.is_set():
        try:
            await _consume_one_session(stop_event)
            backoff = _INITIAL_BACKOFF_SECONDS
        except asyncio.CancelledError:
            raise
        except (
            ConnectionClosed,
            WebSocketException,
            InvalidStatus,
            OSError,
        ) as error:
            log.info("push session ended: %s; reconnecting in %.1fs",
                     error, backoff)
        except Exception as error:  # noqa: BLE001 — keep the loop alive
            log.warning(
                "unexpected error in push consumer: %s; reconnecting in %.1fs",
                error,
                backoff,
            )

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=backoff)
        except asyncio.TimeoutError:
            pass
        backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)
