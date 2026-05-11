"""Test fixtures shared by router tests.

The conftest sets DATABASE_URL to an isolated temp file BEFORE the app is
imported, so the FastAPI app + SQLModel engine pick up the test DB. Each
test gets a fresh database via `reset_db` (autouse).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Iterator
from unittest.mock import MagicMock

import pytest

# Critical: configure DATABASE_URL before any app.* imports.
_TEST_DB = Path(tempfile.gettempdir()) / "comm_os_pytest.sqlite"
if _TEST_DB.exists():
    _TEST_DB.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB}"
os.environ.setdefault("RELAY_URL", "http://test-relay")
# The lifespan event normally spawns a long-lived WebSocket consumer
# pointed at the relay; disable it under pytest so tests don't try to
# reach an unreachable relay (and to avoid leaking background tasks
# between fixtures).
os.environ.setdefault("COMMOS_DISABLE_WS_PUSH", "1")

from fastapi.testclient import TestClient  # noqa: E402

from app import relay_client  # noqa: E402
from app.database import engine  # noqa: E402
from app.database_ext import init_app_db  # noqa: E402
from app.main import app  # noqa: E402
from sqlmodel import SQLModel  # noqa: E402


@pytest.fixture(autouse=True)
def reset_db() -> Iterator[None]:
    _drop_fts(engine)
    SQLModel.metadata.drop_all(engine)
    init_app_db()
    yield
    _drop_fts(engine)
    SQLModel.metadata.drop_all(engine)


def _drop_fts(engine_obj) -> None:
    """The FTS5 virtual table is not in SQLModel metadata, drop it explicitly."""
    from sqlalchemy import text as _sql_text

    with engine_obj.begin() as conn:
        conn.execute(_sql_text("DROP TABLE IF EXISTS message_search"))


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


class MockRelay:
    """Minimal in-memory stand-in for the comm-os-relay server.

    Tests configure the response or exception each relay-client call
    should produce. The fake records every call so tests can assert on
    arguments.
    """

    def __init__(self) -> None:
        self.publish_calls: list[dict] = []
        self.fetch_bundle_calls: list[dict] = []
        self.fetch_bundles_calls: list[str] = []
        self.fetch_stats_calls: list[str] = []
        self.post_message_calls: list[dict] = []
        self.pull_calls: list[str] = []
        self.upload_blob_calls: list[dict] = []
        self.download_blob_calls: list[str] = []
        self.publish_handler = MagicMock(return_value=None)
        self.fetch_bundle_handler: MagicMock = MagicMock()
        # Default: derive `fetch_bundles(u) -> [b]` from the single
        # bundle returned by `fetch_bundle_handler` IF that handler has
        # been configured to return a real `FetchedBundle`. Otherwise
        # return `[]` so callers that exercise sibling discovery on
        # untouched mocks (e.g. own-username lookups in send paths)
        # behave as if no devices are registered for the username.
        def _default_fetch_bundles(username):
            candidate = self.fetch_bundle_handler(username)
            if isinstance(candidate, relay_client.FetchedBundle):
                return [candidate]
            return []

        self.fetch_bundles_handler: MagicMock = MagicMock(
            side_effect=_default_fetch_bundles
        )
        self.fetch_stats_handler: MagicMock = MagicMock(
            return_value=relay_client.BundleStats(
                remaining_one_time_prekeys=100,
                pending_messages=0,
            )
        )
        self.post_message_handler: MagicMock = MagicMock(return_value=None)
        self.pull_handler: MagicMock = MagicMock(return_value=[])
        self.upload_blob_handler: MagicMock = MagicMock(
            side_effect=lambda payload, auth: relay_client.BlobUploadResult(
                blob_id="mocked-blob-id", size=len(payload)
            )
        )
        self.download_blob_handler: MagicMock = MagicMock(return_value=b"")


@pytest.fixture
def mock_relay(monkeypatch: pytest.MonkeyPatch) -> MockRelay:
    fake = MockRelay()

    def fake_publish(payload, auth):
        fake.publish_calls.append({"payload": payload, "auth": auth})
        return fake.publish_handler(payload, auth)

    def fake_fetch_bundle(username, device_id=relay_client.DEFAULT_DEVICE_ID):
        fake.fetch_bundle_calls.append(
            {"username": username, "device_id": device_id}
        )
        return fake.fetch_bundle_handler(username)

    def fake_fetch_bundles(username):
        fake.fetch_bundles_calls.append(username)
        return fake.fetch_bundles_handler(username)

    def fake_fetch_stats(username):
        fake.fetch_stats_calls.append(username)
        return fake.fetch_stats_handler(username)

    def fake_post_message(
        *,
        to_username,
        envelope,
        auth,
        to_device_id=relay_client.DEFAULT_DEVICE_ID,
    ):
        fake.post_message_calls.append(
            {
                "to_username": to_username,
                "to_device_id": to_device_id,
                "envelope": envelope,
                "auth": auth,
            }
        )
        return fake.post_message_handler(
            to_username=to_username,
            to_device_id=to_device_id,
            envelope=envelope,
            auth=auth,
        )

    def fake_pull_pending(auth):
        fake.pull_calls.append(auth.username)
        return fake.pull_handler(auth)

    def fake_upload_blob(payload, auth):
        fake.upload_blob_calls.append({"payload": payload, "auth": auth})
        return fake.upload_blob_handler(payload, auth)

    def fake_download_blob(blob_id, auth):
        fake.download_blob_calls.append(blob_id)
        return fake.download_blob_handler(blob_id, auth)

    monkeypatch.setattr("app.routers.identity.relay_publish_bundle", fake_publish)
    monkeypatch.setattr(
        "app.routers.identity.relay_fetch_bundle_stats", fake_fetch_stats
    )
    monkeypatch.setattr(
        "app.routers.contacts.relay_fetch_bundle", fake_fetch_bundle
    )
    monkeypatch.setattr(
        "app.routers.contacts.relay_fetch_bundles", fake_fetch_bundles
    )
    monkeypatch.setattr(
        "app.routers.conversations.relay_fetch_bundle", fake_fetch_bundle
    )
    monkeypatch.setattr(
        "app.routers.conversations.relay_fetch_bundles", fake_fetch_bundles
    )
    monkeypatch.setattr(
        "app.routers.conversations.relay_post_message", fake_post_message
    )
    monkeypatch.setattr(
        "app.routers.conversations.relay_pull_pending", fake_pull_pending
    )
    monkeypatch.setattr(
        "app.routers.attachments.relay_upload_blob", fake_upload_blob
    )
    # The history-sync flow imports relay_upload_blob/download_blob
    # lazily inside the endpoint and the dispatcher, so patch the
    # module-level symbols too. Same intent as the attachments
    # mocks above — every call site that takes a `relay_client.X`
    # function reference should see the fake.
    monkeypatch.setattr("app.relay_client.upload_blob", fake_upload_blob)
    monkeypatch.setattr("app.relay_client.download_blob", fake_download_blob)
    monkeypatch.setattr(
        "app.routers.attachments.relay_download_blob", fake_download_blob
    )

    return fake
