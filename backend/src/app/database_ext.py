"""App-specific database initialization for CommOs.

Registers SQLModel tables declared by the app and runs lightweight,
idempotent migrations on top of the shared `app.database` helper provided
by commons.
"""

from __future__ import annotations

from sqlalchemy import text

from app import models as _models  # noqa: F401  (registers SQLModel tables)
from app.database import engine, init_db


def _migrate_session_initiated_by_us() -> None:
    """Add `initiated_by_us` to `session` if running against an older db."""
    with engine.begin() as conn:
        rows = conn.execute(text("PRAGMA table_info(session)")).fetchall()
        names = {row[1] for row in rows}
        if rows and "initiated_by_us" not in names:
            conn.execute(
                text(
                    "ALTER TABLE session "
                    "ADD COLUMN initiated_by_us BOOLEAN NOT NULL DEFAULT 0"
                )
            )


def _migrate_identity_seed() -> None:
    """Add `seed` to `identity` if running against an older db.

    Existing identities created before v0.1.8 will have NULL seed and no
    recovery phrase available; they keep working otherwise.
    """
    with engine.begin() as conn:
        rows = conn.execute(text("PRAGMA table_info(identity)")).fetchall()
        names = {row[1] for row in rows}
        if rows and "seed" not in names:
            conn.execute(text("ALTER TABLE identity ADD COLUMN seed BLOB"))


def _migrate_identity_device_id() -> None:
    """Add `device_id` to `identity` for multi-device installs.

    Existing single-device identities keep `device_id=1`. Adding the
    column with NOT NULL DEFAULT 1 backfills existing rows in place.
    """
    with engine.begin() as conn:
        rows = conn.execute(text("PRAGMA table_info(identity)")).fetchall()
        names = {row[1] for row in rows}
        if rows and "device_id" not in names:
            conn.execute(
                text(
                    "ALTER TABLE identity "
                    "ADD COLUMN device_id INTEGER NOT NULL DEFAULT 1"
                )
            )


def _migrate_message_search() -> None:
    """Create the FTS5 virtual table that backs local full-text search.

    Indexes the bodies of 1:1 and channel messages. Triggers keep the
    index in sync with the source tables. On first creation, backfills
    from existing message rows so search works without reindexing.
    """
    with engine.begin() as conn:
        existing = conn.execute(
            text(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name='message_search'"
            )
        ).fetchone()
        if existing:
            return

        conn.execute(
            text(
                "CREATE VIRTUAL TABLE message_search USING fts5("
                "body, kind UNINDEXED, ref_id UNINDEXED"
                ")"
            )
        )

        # 1:1 messages — table name is `message`.
        conn.execute(
            text(
                "CREATE TRIGGER message_search_msg_ai AFTER INSERT ON message "
                "BEGIN INSERT INTO message_search(body, kind, ref_id) "
                "VALUES (NEW.body, '1to1', NEW.id); END"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER message_search_msg_au AFTER UPDATE ON message "
                "BEGIN UPDATE message_search SET body = NEW.body "
                "WHERE kind = '1to1' AND ref_id = NEW.id; END"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER message_search_msg_ad AFTER DELETE ON message "
                "BEGIN DELETE FROM message_search "
                "WHERE kind = '1to1' AND ref_id = OLD.id; END"
            )
        )

        # Channel messages — table name is `channelmessage`.
        conn.execute(
            text(
                "CREATE TRIGGER message_search_chan_ai "
                "AFTER INSERT ON channelmessage "
                "BEGIN INSERT INTO message_search(body, kind, ref_id) "
                "VALUES (NEW.body, 'channel', NEW.id); END"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER message_search_chan_au "
                "AFTER UPDATE ON channelmessage "
                "BEGIN UPDATE message_search SET body = NEW.body "
                "WHERE kind = 'channel' AND ref_id = NEW.id; END"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER message_search_chan_ad "
                "AFTER DELETE ON channelmessage "
                "BEGIN DELETE FROM message_search "
                "WHERE kind = 'channel' AND ref_id = OLD.id; END"
            )
        )

        # Backfill from existing rows (no-op on a fresh install).
        conn.execute(
            text(
                "INSERT INTO message_search(body, kind, ref_id) "
                "SELECT body, '1to1', id FROM message"
            )
        )
        conn.execute(
            text(
                "INSERT INTO message_search(body, kind, ref_id) "
                "SELECT body, 'channel', id FROM channelmessage"
            )
        )


def init_app_db() -> None:
    init_db()
    _migrate_session_initiated_by_us()
    _migrate_identity_seed()
    _migrate_identity_device_id()
    _migrate_message_search()
