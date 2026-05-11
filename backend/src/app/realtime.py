"""In-process pub/sub for backend → frontend push notifications.

The local backend already drains the relay's pending queue in real time
via `app.relay_ws_client`. This module closes the second leg of the
push pipeline: when the local DB acquires new plaintext rows (incoming
or outgoing), publish a small event so a connected frontend SSE client
can refresh without polling.

The bus is intentionally minimal:
  - Events are plain dicts; the SSE endpoint serializes them with
    `json.dumps`.
  - Subscribers receive events through a bounded `asyncio.Queue` so a
    slow/disconnected client cannot stall the publisher.
  - Publish is fire-and-forget; if a subscriber's queue is full, the
    event is dropped for that subscriber. The next event (or the
    frontend's polling fallback) picks up the pieces.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger(__name__)


class LocalEventBus:
    """Process-local publisher/subscriber for realtime UI signals."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._lock = asyncio.Lock()

    async def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=128)
        async with self._lock:
            self._subscribers.add(queue)
        return queue

    async def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        async with self._lock:
            self._subscribers.discard(queue)

    def publish(self, event: dict[str, Any]) -> None:
        """Fan out `event` to every current subscriber.

        Synchronous: callers from FastAPI handlers can publish without
        awaiting. Slow consumers are dropped silently rather than
        blocking the request path.
        """
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                log.debug(
                    "realtime subscriber queue full; dropping %s", event.get("type")
                )

    def subscriber_count(self) -> int:
        """Cheap accessor for tests/metrics."""
        return len(self._subscribers)


# Module-level singleton — every router that needs to publish imports
# this name. Keeping it global is fine for an in-process bus; if we ever
# want to share signals across worker processes we'd swap this for a
# Redis pub/sub or similar without touching call sites.
local_event_bus = LocalEventBus()


def publish_messages_changed(
    *,
    scope: str,
    contact_username: str | None = None,
    channel_id: str | None = None,
) -> None:
    """Convenience helper so call sites stay readable.

    `scope` is one of: `"1to1"`, `"channel"`, `"any"`. The frontend's
    refresh hook does not yet branch on scope (it just refetches the
    visible view), so the field is informational for now.
    """
    event: dict[str, Any] = {"type": "messages_changed", "scope": scope}
    if contact_username:
        event["contact_username"] = contact_username
    if channel_id:
        event["channel_id"] = channel_id
    local_event_bus.publish(event)
