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


def init_app_db() -> None:
    init_db()
    _migrate_session_initiated_by_us()
    _migrate_identity_seed()
