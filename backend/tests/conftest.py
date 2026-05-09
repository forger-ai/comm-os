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
        self.fetch_bundle_calls: list[str] = []
        self.fetch_stats_calls: list[str] = []
        self.post_message_calls: list[dict] = []
        self.pull_calls: list[str] = []
        self.publish_handler = MagicMock(return_value=None)
        self.fetch_bundle_handler: MagicMock = MagicMock()
        self.fetch_stats_handler: MagicMock = MagicMock(
            return_value=relay_client.BundleStats(
                remaining_one_time_prekeys=100,
                pending_messages=0,
            )
        )
        self.post_message_handler: MagicMock = MagicMock(return_value=None)
        self.pull_handler: MagicMock = MagicMock(return_value=[])


@pytest.fixture
def mock_relay(monkeypatch: pytest.MonkeyPatch) -> MockRelay:
    fake = MockRelay()

    def fake_publish(payload, auth):
        fake.publish_calls.append({"payload": payload, "auth": auth})
        return fake.publish_handler(payload, auth)

    def fake_fetch_bundle(username):
        fake.fetch_bundle_calls.append(username)
        return fake.fetch_bundle_handler(username)

    def fake_fetch_stats(username):
        fake.fetch_stats_calls.append(username)
        return fake.fetch_stats_handler(username)

    def fake_post_message(*, to_username, envelope, auth):
        fake.post_message_calls.append(
            {"to_username": to_username, "envelope": envelope, "auth": auth}
        )
        return fake.post_message_handler(
            to_username=to_username, envelope=envelope, auth=auth
        )

    def fake_pull_pending(auth):
        fake.pull_calls.append(auth.username)
        return fake.pull_handler(auth)

    monkeypatch.setattr("app.routers.identity.relay_publish_bundle", fake_publish)
    monkeypatch.setattr(
        "app.routers.identity.relay_fetch_bundle_stats", fake_fetch_stats
    )
    monkeypatch.setattr(
        "app.routers.contacts.relay_fetch_bundle", fake_fetch_bundle
    )
    monkeypatch.setattr(
        "app.routers.conversations.relay_fetch_bundle", fake_fetch_bundle
    )
    monkeypatch.setattr(
        "app.routers.conversations.relay_post_message", fake_post_message
    )
    monkeypatch.setattr(
        "app.routers.conversations.relay_pull_pending", fake_pull_pending
    )

    return fake
